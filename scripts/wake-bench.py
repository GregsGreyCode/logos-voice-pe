#!/usr/bin/env python3
"""Measure logos-wake over the Wyoming protocol, the way Home Assistant talks to it.

    wake-bench.py --wake 127.0.0.1:10400 --tts 127.0.0.1:10200 positives
    wake-bench.py --wake 127.0.0.1:10400 --tts 127.0.0.1:10200 negatives --speech a.wav b.wav
    wake-bench.py --wake 127.0.0.1:10400 idle --container logos-wake --seconds 60

- positives: every Piper voice of logos-tts says each wake sentence ("Hey Finn, what time is
  it?"), clean, in noise (10 dB SNR) and quiet (-20 dB). Counts detections of the right agent and,
  with --realtime, the latency from the end of the name to the Detection event.
- negatives: ordinary speech (16 kHz mono WAV files, e.g. LibriVox) and Piper reading everyday
  sentences that are not wake words; counts every detection (false wakes).
- idle: streams quiet room noise in real time and reports the container's CPU use.

Needs numpy. Talks only to the two addresses given.
"""
from __future__ import annotations

import argparse
import hashlib
import asyncio
import json
import os
import subprocess
import sys
import time
import wave

import numpy as np

RATE = 16000
CHUNK = 1024                      # samples per AudioChunk (64 ms)

WAKE_SENTENCES = [
    ("Hey Finn, what time is it?", "Hey Finn", "alex"),
    ("Finn, turn the kitchen lights off.", "Finn", "alex"),
    ("Hey Home, what's on tomorrow?", "Hey Home", "household"),
    ("Home, is the shopping list empty?", "Home", "household"),
]

ORDINARY = [
    "I'll be home by six, so don't wait for me.", "Hey, have you seen my keys anywhere?",
    "That's fine, I can find it later.", "We went to Finland last winter and it was freezing.",
    "The shark's fin cut through the water.", "Is anyone home? I brought some bread.",
    "Hey there, how was your day?", "I think the fan is broken again.",
    "Let's finish the washing up first.", "My friend Fiona is coming for dinner.",
    "Home made soup is the best thing in winter.", "Hey, look at the time, we should go.",
    "The film finished really late last night.", "Can you put the phone on the charger?",
    "We need milk, eggs and a loaf of bread.", "The train was delayed by twenty minutes.",
    "I'm heading home now, see you soon.", "Hey, did you feed the cat this morning?",
    "It's a fine day for a walk in the park.", "Have you finished reading that book yet?",
    "Turn the music down a little, please.", "What time does the shop close on Sundays?",
    "The heating comes on at half past six.", "Honestly, I don't mind either way.",
    "He fixed the fence at the bottom of the garden.", "When are your parents coming over?",
    "We could have fish and chips on Friday.", "The kettle has just boiled.",
    "I left my umbrella at home again.", "Hey hey, slow down, it's not a race.",
]


def sec(x: float) -> str:
    return f"{x:.2f}"


# ── Wyoming, by hand (as the dashboard does: a few lines of stdlib) ─────────────────────────

async def read_event(reader):
    line = await reader.readline()
    if not line:
        return None
    head = json.loads(line)
    data = dict(head.get("data") or {})
    if head.get("data_length"):
        data.update(json.loads(await reader.readexactly(int(head["data_length"]))))
    payload = await reader.readexactly(int(head["payload_length"])) if head.get("payload_length") else b""
    return head.get("type"), data, payload


def event(kind: str, data: dict | None = None, payload: bytes = b"") -> bytes:
    head = {"type": kind}
    body = json.dumps(data).encode() if data else b""
    if body:
        head["data_length"] = len(body)
    if payload:
        head["payload_length"] = len(payload)
    return json.dumps(head).encode() + b"\n" + body + payload


async def synthesize(addr, text: str, voice: str) -> np.ndarray:
    reader, writer = await asyncio.open_connection(*addr)
    writer.write(event("synthesize", {"text": text, "voice": {"name": voice}}))
    await writer.drain()
    pcm, rate = bytearray(), 22050
    while True:
        ev = await read_event(reader)
        if ev is None:
            break
        kind, data, payload = ev
        if kind in ("audio-start", "audio-chunk") and "rate" in data:
            rate = int(data["rate"])
        if kind == "audio-chunk":
            pcm += payload
        if kind == "audio-stop":
            break
    writer.close()
    x = np.frombuffer(bytes(pcm), dtype=np.int16).astype(np.float32) / 32768.0
    n = int(round(len(x) * RATE / rate))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


async def voices(addr) -> list[str]:
    reader, writer = await asyncio.open_connection(*addr)
    writer.write(event("describe"))
    await writer.drain()
    while True:
        kind, data, _ = await read_event(reader)
        if kind == "info":
            writer.close()
            return [v["name"] for p in data.get("tts", []) for v in p.get("voices", [])]


async def detect(addr, audio: np.ndarray, realtime: bool, names=None) -> list[dict]:
    """Stream ``audio`` (float32, 16 kHz) like Home Assistant; return the detections with the
    audio position (s) and, when real time, the wall-clock lag behind the audio."""
    reader, writer = await asyncio.open_connection(*addr)
    writer.write(event("detect", {"names": names} if names else None))
    writer.write(event("audio-start", {"rate": RATE, "width": 2, "channels": 1}))
    await writer.drain()
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    found: list[dict] = []
    t0 = time.monotonic()

    async def listen():
        while True:
            ev = await read_event(reader)
            if ev is None:
                return
            kind, data, _ = ev
            if kind == "detection":
                found.append({"name": data.get("name"), "pos": (data.get("timestamp") or 0) / 1000,
                              "wall": time.monotonic() - t0})
            if kind == "not-detected":
                return

    task = asyncio.create_task(listen())
    step = CHUNK * 2
    for i in range(0, len(pcm), step):
        writer.write(event("audio-chunk", {"rate": RATE, "width": 2, "channels": 1}, pcm[i:i + step]))
        await writer.drain()
        if realtime:
            ahead = (i + step) / 2 / RATE - (time.monotonic() - t0)
            if ahead > 0:
                await asyncio.sleep(ahead)
    writer.write(event("audio-stop"))
    await writer.drain()
    try:
        await asyncio.wait_for(task, 10)
    except asyncio.TimeoutError:
        task.cancel()
    writer.close()
    return found


# ── Audio helpers ───────────────────────────────────────────────────────────────────────────

def noise(n: int, rng) -> np.ndarray:
    """Pink-ish room noise, unit RMS."""
    white = rng.standard_normal(n).astype(np.float32)
    pink = np.convolve(white, np.ones(8) / 8, mode="same")
    return pink / (np.sqrt(np.mean(pink ** 2)) + 1e-9)


def rms(x):
    return float(np.sqrt(np.mean(x ** 2)) + 1e-9)


def lead_in(x: np.ndarray) -> float:
    """Seconds of silence before speech starts (20 ms frames over 2 % of the peak)."""
    f = 320
    for i in range(0, len(x) - f, f):
        if np.max(np.abs(x[i:i + f])) > 0.02 * (np.max(np.abs(x)) + 1e-9):
            return i / RATE
    return 0.0


def speech_end(x: np.ndarray) -> float:
    f = 320
    peak = np.max(np.abs(x)) + 1e-9
    for i in range(len(x) - f, 0, -f):
        if np.max(np.abs(x[i:i + f])) > 0.02 * peak:
            return (i + f) / RATE
    return len(x) / RATE


def read_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2, path
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


# ── The three measurements ──────────────────────────────────────────────────────────────────

async def spoken(args, text: str, voice: str) -> np.ndarray:
    """Piper's audio for ``text``, kept in --cache so a second run (a threshold sweep) is quick."""
    path = os.path.join(args.cache, f"{voice}-{hashlib.sha1(text.encode()).hexdigest()[:12]}.npy") if args.cache else None
    if path and os.path.exists(path):
        return np.load(path)
    x = await synthesize(args.tts, text, voice)
    if path:
        os.makedirs(args.cache, exist_ok=True)
        np.save(path, x)
    return x


async def positives(args) -> dict:
    rng = np.random.default_rng(1)
    vs = await voices(args.tts)
    jobs = []
    for v in vs:
        for text, name, agent in WAKE_SENTENCES:
            full = await spoken(args, text, v)
            alone = await spoken(args, name + ".", v)
            name_end = lead_in(full) + (speech_end(alone) - lead_in(alone))
            pad = 1.0
            for cond in args.conditions:
                x = full.copy()
                if cond == "quiet":
                    x *= 0.1
                body = np.concatenate([np.zeros(int(pad * RATE), np.float32), x, np.zeros(RATE, np.float32)])
                if cond == "noise":
                    body = body + noise(len(body), rng) * rms(x) / (10 ** (10 / 20))
                else:
                    body = body + noise(len(body), rng) * 0.0005     # a quiet room, never digital silence
                jobs.append({"voice": v, "text": text, "name": name, "agent": agent, "cond": cond,
                             "audio": body, "name_end": pad + name_end})
    sem = asyncio.Semaphore(args.parallel)

    async def run(j):
        async with sem:
            found = await detect(args.wake, j["audio"], args.realtime)
        first = found[0] if found else None
        # Any phrase of the right agent counts (a spelling variant such as "hey_fin" too).
        expected = {"alex": "fin", "household": "home"}[j["agent"]]
        j.update(hit=bool(first and expected in (first["name"] or "")), first=first and first["name"],
                 latency=(first["wall"] - j["name_end"]) if (first and args.realtime) else None,
                 pos_after_name=(first["pos"] - j["name_end"]) if first else None)
        del j["audio"]
        return j

    rows = await asyncio.gather(*(run(j) for j in jobs))
    out = {"total": len(rows), "by": {}}
    for key in ("name", "cond"):
        for val in sorted({r[key] for r in rows}):
            sub = [r for r in rows if r[key] == val]
            out["by"][f"{key}={val}"] = f"{sum(r['hit'] for r in sub)}/{len(sub)}"
    out["hits"] = sum(r["hit"] for r in rows)
    lat = sorted(r["latency"] for r in rows if r["latency"] is not None and r["hit"])
    if lat:
        out["latency_s"] = {"median": sec(lat[len(lat) // 2]), "p90": sec(lat[int(len(lat) * 0.9)]),
                            "max": sec(lat[-1])}
    pos = sorted(r["pos_after_name"] for r in rows if r["hit"])
    if pos:
        out["audio_pos_after_name_end_s"] = {"median": sec(pos[len(pos) // 2]), "max": sec(pos[-1])}
    out["misses"] = [f"{r['voice']} / {r['cond']} / {r['text']} -> {r['first']}" for r in rows if not r["hit"]]
    return out


async def negatives(args) -> dict:
    rng = np.random.default_rng(2)
    out = {"files": {}, "false_wakes": 0, "minutes": 0.0, "detections": []}
    clips = [(os.path.basename(p), read_wav(p)) for p in args.speech]
    if args.tts:
        vs = await voices(args.tts)
        parts = []
        for i, text in enumerate(ORDINARY * 2):
            parts.append(await spoken(args, text, vs[i % len(vs)]))
            parts.append(np.zeros(int(0.4 * RATE), np.float32))
        clips.append(("piper-everyday", np.concatenate(parts)))
    for label, x in clips:
        x = x + noise(len(x), rng) * 0.0005
        found = await detect(args.wake, x, realtime=False)
        mins = len(x) / RATE / 60
        out["files"][label] = {"minutes": round(mins, 1), "false_wakes": len(found),
                               "names": [f"{d['name']}@{d['pos']:.1f}s" for d in found]}
        out["false_wakes"] += len(found)
        out["minutes"] += mins
    out["minutes"] = round(out["minutes"], 1)
    out["per_hour"] = round(out["false_wakes"] / (out["minutes"] / 60), 1) if out["minutes"] else None
    del out["detections"]
    return out


def cpu_usec(container: str) -> int:
    cid = subprocess.run(["docker", "inspect", "-f", "{{.Id}}", container], capture_output=True,
                         text=True, check=True).stdout.strip()
    for path in (f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/cpu.stat", f"/sys/fs/cgroup/docker/{cid}/cpu.stat"):
        if os.path.exists(path):
            for line in open(path):
                if line.startswith("usage_usec"):
                    return int(line.split()[1])
    raise SystemExit("cannot find the container's cpu.stat")


async def idle(args) -> dict:
    rng = np.random.default_rng(3)
    x = noise(int(args.seconds * RATE), rng) * 0.003
    before, t0 = cpu_usec(args.container), time.monotonic()
    found = await detect(args.wake, x, realtime=True)
    used, wall = (cpu_usec(args.container) - before) / 1e6, time.monotonic() - t0
    return {"seconds": round(wall, 1), "cpu_seconds": round(used, 2),
            "cpu_percent_of_one_core": round(100 * used / wall, 1), "false_wakes": len(found)}


def addr(s: str):
    host, port = s.rsplit(":", 1)
    return host, int(port)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wake", type=addr, required=True)
    ap.add_argument("--tts", type=addr)
    ap.add_argument("--cache", help="folder to keep Piper's audio in between runs")
    sub = ap.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("positives")
    p.add_argument("--realtime", action="store_true")
    p.add_argument("--parallel", type=int, default=4)
    p.add_argument("--conditions", nargs="+", default=["clean", "noise", "quiet"])
    n = sub.add_parser("negatives")
    n.add_argument("--speech", nargs="*", default=[])
    i = sub.add_parser("idle")
    i.add_argument("--container", default="logos-wake")
    i.add_argument("--seconds", type=float, default=60)
    args = ap.parse_args()
    result = asyncio.run({"positives": positives, "negatives": negatives, "idle": idle}[args.mode](args))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
