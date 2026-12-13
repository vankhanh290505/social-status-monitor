#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$(realpath -- "$0")")"
if [[ ! -f bot.py || ! -x .venv/bin/python ]]; then
  echo 'Missing bot.py or virtual environment.'
  exit 1
fi
# Serialize restarts; the descriptor is closed for the background bot.
exec 9>.update.lock
flock -n 9 || { echo 'An update is already running.'; exit 1; }
git pull --ff-only origin main
.venv/bin/python -m py_compile bot.py
# Only stop the bot in this repository, never another project's Python process.
.venv/bin/python - <<'PY'
import os, pathlib, signal, time
root = pathlib.Path.cwd()
def matching():
    found=[]
    for p in pathlib.Path('/proc').iterdir():
        if not p.name.isdigit(): continue
        try:
            if (p/'cwd').resolve()!=root: continue
            args=(p/'cmdline').read_bytes().split(b'\0')
            if not args or not pathlib.Path(os.fsdecode(args[0])).name.startswith('python'): continue
            rest=[os.fsdecode(a) for a in args[1:] if a]
            if rest not in (['bot.py'],['-u','bot.py'],[str(root/'bot.py')],['-u',str(root/'bot.py')]): continue
            found.append(int(p.name))
        except (OSError, ValueError): continue
    return found
for pid in matching():
    try: os.kill(pid,signal.SIGTERM)
    except ProcessLookupError: pass
for _ in range(50):
    if not matching(): break
    time.sleep(.2)
else:
    raise SystemExit('Old bot still running; restart canceled.')
PY
nohup .venv/bin/python -u bot.py > bot.log 2>&1 < /dev/null 9>&- &
pid=$!
sleep 2
if ! kill -0 "$pid" 2>/dev/null; then
  echo 'Bot did not start. Check bot.log.'
  tail -n 10 bot.log
  exit 1
fi
# Install the short alias once; effective in newly opened Bash sessions.
line='alias update='\''bash "$HOME/social-status-monitor/update.sh"'\'''
touch "$HOME/.bashrc"
if ! grep -Fqx "$line" "$HOME/.bashrc"; then
  printf '\n%s\n' "$line" >> "$HOME/.bashrc"
fi
echo "Bot process started (PID $pid). Check Telegram /start."
echo 'For this terminal run: source ~/.bashrc'
