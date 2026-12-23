@echo off
title Qwen 4 for Kiru - close this window to stop
cd /d "%~dp0"
rem Kiru starts this by itself. It answers only this PC (127.0.0.1) and nothing is uploaded.
rem Tuned on an RTX 4070 SUPER (12 GB) with 32 GB of RAM. If it runs out of graphics memory, lower --moe-cache-mib (4100 to 3500).
curl.exe -s -o nul http://127.0.0.1:8080/health && exit /b
if not exist models\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf (echo The model isn't here yet. Run setup-ai.cmd first. & pause & exit /b 1)
llama.cpp\llama-server.exe ^
  -m models\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf ^
  --ple models\Qwen4-35B-A3B-engram-Q8_0.gguf_file ^
  --mmproj models\mmproj-F16.gguf ^
  --alias qwen4-35b -lm mmap --lazy-mode on -ot per_layer_token_embd=CPU ^
  -ngl 999 -cmoe --fit off -np 1 --moe-cache-mib 4100 -cram 1024 ^
  -fa on -ctk q8_0 -ctv q8_0 -c 65536 -b 2048 -ub 2048 -t 8 -tb 16 --jinja ^
  --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 ^
  --host 127.0.0.1 --port 8080
pause
