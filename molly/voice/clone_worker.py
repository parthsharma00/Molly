"""Runs a voice cloning model in its own process, using the .venv-voice environment.

Kept separate because the model needs several GB of its own packages, and because ending the
process is the only sure way to give all of its GPU memory back. It must not import the rest
of Molly. It only reads the local reference recording and never uses the network.

In (stdin):   one JSON object per line: {"id": 1, "text": "..."} or {"cancel": 1}
Out (stdout): 4-byte length, JSON header, then header["bytes"] bytes of 16-bit mono audio
"""
import json
import os
import queue
import struct
import sys
import threading
import time

started = time.time()
commands = os.fdopen(os.dup(0), encoding="utf-8")
os.dup2(os.open(os.devnull, os.O_RDONLY), 0)  # libraries that inspect stdin would hang while we wait on the pipe
channel = os.fdopen(os.dup(1), "wb")
os.dup2(2, 1)  # libraries print to stdout, which would corrupt the channel
sys.stdout = sys.stderr
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")

jobs: "queue.Queue[dict]" = queue.Queue()
cancelled: "set[int]" = set()


def send(payload: bytes = b"", **header) -> None:
    head = json.dumps({**header, "bytes": len(payload)}).encode()
    channel.write(struct.pack("<I", len(head)) + head + payload)
    channel.flush()


def listen() -> None:
    for line in commands:
        message = json.loads(line)
        if "cancel" in message:
            cancelled.add(message["cancel"])
        else:
            jobs.put(message)
    os._exit(0)  # Molly has gone, however that happened


def load_qwen(audio: str, text: str):
    from faster_qwen3_tts import FasterQwen3TTS
    model = FasterQwen3TTS.from_pretrained("Qwen/Qwen3-TTS-12Hz-0.6B-Base")

    def speak(line: str):
        for chunk, rate, _ in model.generate_voice_clone_streaming(
                text=line, language="English", ref_audio=audio, ref_text=text, chunk_size=CHUNK):
            yield rate, chunk
    return speak


def load_chatterbox(audio: str, text: str):
    from chatterbox.tts_turbo import ChatterboxTurboTTS
    model = ChatterboxTurboTTS.from_pretrained("cuda")
    model.prepare_conditionals(audio)

    def speak(line: str):
        yield model.sr, model.generate(line).cpu().numpy()
    return speak


CHUNK = 4  # codec frames per piece of audio; 4 is about a third of a second


def main() -> None:
    threading.Thread(target=listen, daemon=True).start()
    engine, audio, text_file = sys.argv[1:4]
    try:
        import numpy as np
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError("No supported NVIDIA graphics card was found")
        with open(text_file, encoding="utf-8") as f:
            text = f.read().strip()
        speak = {"qwen": load_qwen, "chatterbox": load_chatterbox}[engine](audio, text)
        for _ in speak("Hello, it's lovely to meet you."):  # the first run is slow, so do it now
            pass
        torch.cuda.empty_cache()  # loading leaves over 1 GB reserved that the language model needs
    except Exception as exc:
        import traceback
        traceback.print_exc()
        send(event="failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return
    send(event="ready", seconds=round(time.time() - started, 1),
         gpu_mb=torch.cuda.memory_reserved() // 2**20)
    while True:
        job = jobs.get()
        try:
            for rate, sound in speak(job["text"]):
                if job["id"] in cancelled:
                    break
                sound = np.clip(np.asarray(sound, dtype="float32").reshape(-1), -1, 1)
                send((sound * 32767).astype("<i2").tobytes(), event="audio", id=job["id"], rate=int(rate))
            send(event="end", id=job["id"])
        except Exception as exc:
            import traceback
            traceback.print_exc()
            send(event="error", id=job["id"], error=f"{type(exc).__name__}: {exc}"[:300])
        cancelled.discard(job["id"])


if __name__ == "__main__":
    main()
