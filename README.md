# LAN File Hub (Python)

Simple website to transfer files between your 2 iMac + 2 PC on the same network.

## Features
- User ID + password login (session protected)
- Admin console to create users, disable/enable users, reset passwords
- Activity tracking in admin console only (who transferred, action, source IP, time, bytes)
- Separate sections:
  - `File Transfer` for temporary transfer files
  - `File Manager` for permanent folder/file management
- Finder/Explorer-like centered file manager UI (no side tree)
- Create folders and manage nested paths directly in the web UI
- Upload files into the current folder path
- Rename/delete both files and folders (explicit folder delete action)
- Upload multiple files from browser
- Drag-and-drop upload with live progress
- Download files from any machine on your LAN
- Search, sort, and filter inside the current folder
- Multi-select files and download as one ZIP bundle
- Rename files directly from the dashboard
- Copy direct download links with one click
- Transfer auto-delete retention options: `3`, `7`, `10`, `15` days
- Path-based storage rooted in `storage/` (or your custom `FILE_HUB_STORAGE`)

## 1) Start on one main machine

```bash
cd /Users/alterego360/Documents/FTP_ALTEREGO
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Windows PowerShell activate:

```powershell
.\.venv\Scripts\Activate.ps1
```

The server runs on `http://0.0.0.0:5050`.

## 2) Open from other computers

On any iMac/PC on the same router:

```text
http://<MAIN_MACHINE_IP>:5050
```

Example: `http://192.168.1.20:5050`

## 3) Optional settings

```bash
export PORT=5050
export MAX_UPLOAD_MB=20480
export FILE_HUB_STORAGE=/path/to/big-disk
export FILE_HUB_DB=/path/to/lan_file_hub.db
export SECRET_KEY='replace-with-random-secret'
export LAN_HUB_ADMIN_USER='admin'
export LAN_HUB_ADMIN_PASS='admin123'
export TRANSFER_CLEANUP_INTERVAL_SEC=300
python app.py
```

## 4) Login and admin control

- Open `http://<MAIN_MACHINE_IP>:5050/login`
- Default first admin:
  - User ID: `admin`
  - Password: `admin123`
- Change admin password immediately from **Admin Console**.
- Admin Console path: `http://<MAIN_MACHINE_IP>:5050/admin`

## 5) Sections

- File Manager: `http://<MAIN_MACHINE_IP>:5050/manager`
- File Transfer: `http://<MAIN_MACHINE_IP>:5050/transfer`
- Transfer files are stored under `storage/_Transfers` and auto-delete after selected days.

## Notes
- Keep this app on trusted local network only.
- For best speed use Ethernet on all devices.
- 1Gbps network is usually up to about 100-115 MB/s per connection.
- Default app port is `5050`.
- If clients cannot connect, allow inbound TCP port `5050` in OS firewall.
