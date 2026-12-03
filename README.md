# J2 Cloud

Personal cloud storage app for Android (Termux).

## Requirements
- Termux with Python 3
- `pkg install python`
- `pkg install git` (optional)

## Quick Start

```bash
cd ~/j2cloud
./start_j2cloud.sh
```

Server starts on `http://localhost:8080`. Open in browser.

## Remote Access (Different Networks)

To expose J2 Cloud to other devices over the internet (e.g. your phone at home, another device on mobile data), use the built-in SSH tunnel:

```bash
./start_j2cloud.sh --tunnel
```

This starts the server plus a serveo.net reverse tunnel. After ~5 seconds you'll see output like:

```
==================================================
  Tunnel is live!
  Public URL: https://abc123def456.serveousercontent.com
  Share this URL to access J2 Cloud from any device.
==================================================
```

Open that public URL from any browser — including another phone — to access your cloud storage remotely. The tunnel stays active as long as the script runs; if it drops it auto-reconnects.

To stop: press **Ctrl+C** in the terminal.

> **Note:** serveo.net requires an active internet connection on the J2 Prime. Your A14 can then reach J2 Cloud through the tunnel regardless of whether both devices share WiFi.

## Features
- File upload/download (drag & drop supported)
- Folder creation, rename, move, copy
- Image viewer, video player
- Search across files
- Dark theme UI
- Multi-device sessions management
- Password change

## Project Structure
```
j2cloud/
├── server/
│   ├── app.py          # Flask-like HTTP server (stdlib only)
│   ├── requirements.txt
│   └── static/         # Frontend assets
│       ├── index.html
│       ├── css/style.css
│       └── js/app.js
├── start_j2cloud.sh    # Launcher script
└── icon.png            # App icon
```
