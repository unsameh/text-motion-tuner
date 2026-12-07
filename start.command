#!/bin/bash
# Double-click to start Text Motion Tuner: runs the local font server and opens the page.
cd "$(dirname "$0")"
PORT=8790
( sleep 1.5; open "http://localhost:$PORT/" ) &
python3 serve.py $PORT
