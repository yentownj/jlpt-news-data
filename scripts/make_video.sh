#!/usr/bin/env bash
set -euo pipefail

# 逐句画面（插画背景+读音/原句/中文）+ 底部青色音频波形
ffmpeg -y -f concat -safe 0 -i build/frames.txt -i build/audio.mp3 \
  -filter_complex "[1:a]showwaves=s=760x90:mode=cline:scale=sqrt:colors=0x2b49bc,format=rgba,colorchannelmixer=aa=0.9[wave];[0:v][wave]overlay=(W-w)/2:H-h-24,fps=24,format=yuv420p[v]" \
  -map "[v]" -map 1:a \
  -c:v libx264 -crf 23 -preset veryfast \
  -c:a aac -b:a 64k -ac 1 \
  -shortest -movflags +faststart \
  build/output.mp4

ls -lh build/output.mp4
