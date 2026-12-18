# RelayChat — Python Client–Server Messaging Application

RelayChat is a terminal-based instant messaging application built with Python's
standard library. It demonstrates TCP networking, a JSON application protocol,
concurrent client handling, authentication, persistent messages, contact
management, and file sharing.

## Features

- Account registration and login.
- Salted PBKDF2-HMAC-SHA256 password hashing.
- Real-time one-to-one text messaging.
- Offline message storage and delivery at the recipient's next login.
- Conversation history (latest 50 messages).
- User directory and personal contact list.
- File upload, notification, and download (maximum 5 MB per file).
- SQLite persistence, input validation, error responses, and server logging.

## Requirements

- Python 3.10 or later.
- No third-party Python packages are required.

## Run locally

Open two terminal windows in this project folder.

**Terminal 1 — start the server**
```bash
python server.py
```

**Terminal 2 — start client A**
```bash
python client.py
```

**Terminal 3 — start client B**
```bash
python client.py
```

Register two different usernames. Use `/help` in either client to see all
commands. Example:

```text
/add alex
/send alex Hello, this is a test.
```

For file sharing:
```text
/file alex ./example.pdf
```
The recipient sees a file notification containing a file ID, then downloads it:
```text
/download FILE_ID
```
Files downloaded by the client are saved in a local `downloads/` folder.

## Connect over a LAN

Start the server on a computer reachable by the clients. Find that computer's
LAN IP address, allow inbound TCP port 5050 in its firewall, then connect with:

```bash
python client.py --host 192.168.1.20 --port 5050
```

Replace the example address with the server's actual LAN IP. The default server
binds to `0.0.0.0:5050`; the default client connects to `127.0.0.1:5050`.

## Configuration

Environment variables:
- `RELAY_HOST` — server bind address (default `0.0.0.0`).
- `RELAY_PORT` — TCP port (default `5050`).
- `RELAY_DB` — SQLite database path (default `data/relaychat.sqlite3`).
- `RELAY_UPLOADS` — file storage directory (default `data/uploads`).
- `RELAY_LOG_LEVEL` — logging level (default `INFO`).

Example:
```bash
RELAY_PORT=6060 python server.py
python client.py --host 127.0.0.1 --port 6060
```

## Protocol overview

Each TCP connection carries UTF-8 JSON objects separated by newline characters
(NDJSON). Requests include `action` and `request_id`. Responses echo the
`request_id`, allowing the client to match replies to pending requests.
Unsolicited server events use `type` values such as `incoming_message` and
`file_available`. File bytes are Base64 encoded in an `upload_file` request or
`download_file` response.

Main actions: `register`, `login`, `logout`, `users`, `add_contact`,
`contacts`, `send_message`, `history`, `upload_file`, and `download_file`.

## Important security note

This is an educational project, not a production-ready public messaging
service. TCP does not encrypt traffic. For deployment beyond a trusted lab or
local network, add TLS, rate limiting, stronger operational controls, file
scanning, abuse controls, and a more scalable delivery architecture. Do not
reuse important passwords on this demonstration server.
