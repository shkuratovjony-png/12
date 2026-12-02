"""Serve the fixed public candle tape for the manual historical replay."""

import gzip
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from november_market_replay import DAY, OFFSET, SYMBOLS, download, log, stamp

START = stamp('2026-11-24')-OFFSET
END = stamp('2026-11-27')-OFFSET
WARM = START-2*DAY
state = {'phase':'downloading','experiment':'manual_chart_replay_3pct'}
tape = None


def load():
    global tape
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            data = list(pool.map(lambda s: download(s,WARM,START,END,True),SYMBOLS))
        tape = gzip.compress(json.dumps({'start':START,'end':END,'warm':WARM,'data':dict(zip(SYMBOLS,data))},
                                        separators=(',',':'),allow_nan=False).encode())
        state['phase'] = 'complete'
    except Exception as exc:
        state.update(phase='failed',error=str(exc))
    log('MANUAL_CHART_TAPE',state)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if urlparse(self.path).path == '/chart-tape' and tape is not None:
            self.send_response(200)
            self.send_header('Content-Type','application/gzip')
            self.send_header('Content-Length',str(len(tape)))
            self.end_headers()
            self.wfile.write(tape)
            return
        data = json.dumps(state).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(data)


def run():
    threading.Thread(target=load,daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
