#!/usr/bin/env bash
set -euo pipefail

ffmpeg -y -loop 1 -i build/bg.jpg -i build/audio.mp3 \
  -vf "subtitles=build/sub.srt:force_style='FontName=Noto Sans CJK JP,FontSize=22,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H80000000,BorderStyle=4,Outline=1,Alignment=2,MarginV=36'" \
  -c:v libx264 -tune stillimage -r 2 -crf 28 -pix_fmt yuv420p \
  -c:a aac -b:a 64k -ac 1 \
  -shortest -movflags +faststart \
  build/output.mp4

ls -lh build/output.mp4
