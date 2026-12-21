"""探针：验证本机 Chrome 是否支持 CDP 原生标签页录制（带音频）。

原理：Chrome 实验性的 Page.startScreenRecording 在浏览器进程内录制标签页。
录制产物是 MP4，用 FFmpeg 解码音轨确认是否实际录到声音。

用法（在 douyin-mcp-py 的虚拟环境里跑，已有 playwright）：
  # 1. 先自测：本地生成一段蜂鸣音+动画，录 5 秒，验证实际音量
  python probe_cdp_record.py

  # 2. 录允许使用的视频页，确认未静音播放后开始录制
  python probe_cdp_record.py --url "https://www.douyin.com/video/<id>" --seconds 15

只读探针：不登录、不点赞、不收藏、不发布。输出 mp4 和检查结果。
"""
import argparse
import asyncio
import base64
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from playwright.async_api import async_playwright

TEST_PAGE = """
<!doctype html><meta charset="utf-8"><title>cdp-record-probe</title>
<canvas id="c" width="640" height="360"></canvas>
<script>
const ctx = document.getElementById('c').getContext('2d');
let t = 0;
setInterval(() => {
  t += 1;
  ctx.fillStyle = `hsl(${t * 7 % 360}, 80%, 50%)`;
  ctx.fillRect(0, 0, 640, 360);
  ctx.fillStyle = '#fff'; ctx.font = '48px sans-serif';
  ctx.fillText('probe ' + t, 40, 180);
}, 100);
// 蜂鸣音：每秒一个不同频率的音，方便确认音频轨不是静音
const ac = new AudioContext();
let i = 0;
const beep = () => {
  const o = ac.createOscillator(), g = ac.createGain();
  o.frequency.value = 440 + (i++ % 5) * 110;
  g.gain.value = 0.15;
  o.connect(g).connect(ac.destination);
  o.start(); o.stop(ac.currentTime + 0.4);
};
beep(); setInterval(beep, 1000);
</script>
"""


def measure_audio(path: Path, ffmpeg: str | None = None) -> dict:
    search_path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    ffmpeg = ffmpeg or shutil.which("ffmpeg", path=search_path)
    if not ffmpeg:
        return {"checked": False, "error": "找不到 FFmpeg，无法确认音频信号"}
    try:
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-i", str(path), "-map", "0:a:0",
             "-vn", "-af", "astats", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"checked": False, "error": str(exc)}
    log = result.stderr
    if result.returncode:
        if "matches no streams" in log:
            return {"checked": True, "has_audio": False, "has_signal": False}
        return {"checked": False, "error": log.strip().splitlines()[-1] if log.strip() else "FFmpeg 解码失败"}
    peaks = re.findall(r"Peak level dB:\s*(\S+)", log)
    levels = re.findall(r"RMS level dB:\s*(\S+)", log)
    if not peaks or not levels:
        return {"checked": False, "error": "FFmpeg 未返回音量统计"}
    return {"checked": True, "has_audio": True, "has_signal": peaks[-1] != "-inf",
            "peak_dbfs": peaks[-1], "rms_dbfs": levels[-1]}


async def record_page(page, seconds: float, out: Path) -> dict:
    cdp = await page.context.new_cdp_session(page)
    version = await cdp.send("Browser.getVersion")
    print(f"浏览器: {version.get('product')}")
    # 只为拿音频：帧率和分辨率压到最低，文件小、编码负担小
    await cdp.send("Page.startScreenRecording", {
        "audio": True,
        "frameRate": 10,
        "maxWidth": 640,
        "maxHeight": 360,
    })
    print(f"录制中 {seconds} 秒 ...")
    await asyncio.sleep(seconds)
    stopped = await cdp.send("Page.stopScreenRecording")
    handle = stopped.get("stream")
    if not handle:
        raise RuntimeError("stopScreenRecording 没返回 stream handle")
    chunks = []
    try:
        while True:
            part = await cdp.send("IO.read", {"handle": handle})
            data = part.get("data") or ""
            if data:
                chunks.append(base64.b64decode(data) if part.get("base64Encoded")
                              else data.encode())
            if part.get("eof"):
                break
    finally:
        try:
            await cdp.send("IO.close", {"handle": handle})
        except Exception:
            pass
    blob = b"".join(chunks)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)
    return {
        "bytes": len(blob),
        "has_av1": b"av01" in blob,
        "has_opus": b"Opus" in blob or b"opus" in blob,
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", help="要录的视频页 URL；不填则跑本地自测页")
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--out", default="probe-record.mp4")
    ap.add_argument("--ffmpeg", help="FFmpeg 的路径，默认从 Python 安装目录和 PATH 查找")
    ap.add_argument("--headless", action="store_true",
                    help="无头模式（自测可用；真实页面建议有头，和 MCP 一致）")
    args = ap.parse_args()

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel="chrome", headless=args.headless,
            ignore_default_args=["--mute-audio"],
            args=["--autoplay-policy=no-user-gesture-required"])
        page = await browser.new_page(viewport={"width": 640, "height": 360})
        if args.url:
            await page.goto(args.url, wait_until="domcontentloaded")
            await page.wait_for_timeout(3000)
            # 尝试让页面里的视频以正常速度、非静音播放
            played = await page.evaluate("""async () => {
              const v = document.querySelector('video');
              if (!v) return false;
              v.muted = false; v.volume = 1; v.playbackRate = 1;
              await v.play();
              return !v.paused && !v.muted && v.volume > 0;
            }""")
            if not played:
                raise RuntimeError("页面没有处于非静音播放状态的视频")
        else:
            await page.set_content(TEST_PAGE)
            await page.wait_for_timeout(500)
        result = await record_page(page, args.seconds, Path(args.out))
        await browser.close()

    print(f"输出: {args.out}  大小: {result['bytes']} 字节")
    print(f"AV1 视频轨: {'有' if result['has_av1'] else '无'}  "
          f"Opus 音频轨: {'有' if result['has_opus'] else '无'}")
    audio = measure_audio(Path(args.out), args.ffmpeg)
    if not audio["checked"]:
        raise SystemExit(f"音频未验证：{audio['error']}")
    if not audio["has_audio"]:
        raise SystemExit("录制文件没有音轨。")
    if not audio["has_signal"]:
        raise SystemExit("音轨存在，但解码后的样本全是静音。")
    print(f"音频有效，峰值 {audio['peak_dbfs']} dBFS，RMS {audio['rms_dbfs']} dBFS。")


if __name__ == "__main__":
    asyncio.run(main())
