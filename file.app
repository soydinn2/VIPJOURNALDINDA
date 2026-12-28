{
"name": "dct-trading-journal",
"version": "4.0.0",
"runtime": "python-3.11",
"entrypoint": "main.py",
"start_command": "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}",
"healthcheck": {
"path": "/api/health",
"interval_seconds": 30,
"timeout_seconds": 5
},
"static_files": [
"index.html",
"manifest.json",
"sw.js"
],
"modules": [
"main.py",
"quant.py"
],
"env": {
"DCT_RTDB_URL": "https://dct-journal-vip3-default-rtdb.firebaseio.com",
"PYTHONUNBUFFERED": "1",
"PORT": "8000"
},
"targets": [
"phone",
"iphone",
"ipad",
"tablet",
"laptop",
"macbook",
"desktop"
]
}
