"""Run local speech recognition without sharing the MCP input stream."""

import json
import os
from pathlib import Path
import shutil
import sys


def main() -> None:
    media_path, model_name = sys.argv[1:]
    search_path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    if not shutil.which("ffmpeg", path=search_path):
        sys.exit("FFmpeg is required for Whisper. Install ffmpeg and add it to PATH.")
    os.environ["PATH"] = search_path

    import whisper

    model = whisper.load_model(model_name)
    result = model.transcribe(media_path, language="zh", fp16=model.device.type != "cpu", verbose=None)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
