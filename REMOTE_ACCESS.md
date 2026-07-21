# Remote Access And Always-On Deployment

You cannot reliably access this app from every device while it is running only on a sleeping laptop or desktop.

When the machine sleeps:

- Docker stops receiving CPU time.
- The web server cannot answer requests.
- Background prediction and outcome collection pause.
- Home internet/router changes can break access.

For access from all devices, from any network, while your local machine is asleep, run the app on an always-on host.

## Best Setup

Use a small cloud VPS, mini server, or always-on machine and run Docker there.

Recommended architecture:

```text
Phone / laptop / tablet
        |
        | HTTPS or server IP
        v
Always-on VPS / server
        |
        v
Docker container: kalshi-btc-predictor
        |
        v
Persistent Docker volume: SQLite + cache + model history
```

## Security Requirement

Do not expose this app publicly without a password.

The app supports optional HTTP Basic Auth:

```bash
ACCESS_USERNAME=admin
ACCESS_PASSWORD=use-a-long-random-password
```

If `ACCESS_PASSWORD` is blank, the app stays open for local use.
If `ACCESS_PASSWORD` is set, the browser asks for username/password before showing any page or API data.

## Cloud VPS Deployment

1. Copy this project to the server.

2. Create `.env` from the example:

```bash
cp .env.example .env
```

3. Edit `.env` and set at least:

```bash
APP_HOST=0.0.0.0
APP_PORT=8080
APP_PUBLIC_PORT=8080
ACCESS_USERNAME=admin
ACCESS_PASSWORD=replace-this-with-a-long-password
BACKGROUND_COLLECTOR_ENABLED=true
BACKGROUND_SPOT_SECONDS=1
BACKGROUND_PREDICTION_SECONDS=30
BACKGROUND_OUTCOME_SECONDS=45
BACKGROUND_HISTORY_SECONDS=300
DATA_RETENTION_DAYS=30
EVENT_FEE_DOLLARS=0.02
```

4. Start the cloud deployment:

```bash
docker compose -f docker-compose.cloud.yml up -d --build
```

5. Open the app from any device:

```text
http://YOUR_SERVER_IP:8080
```

If you add a domain and HTTPS reverse proxy, use:

```text
https://your-domain.example
```

## Same-Network Access Only

If the app runs on your current computer and all devices are on the same Wi-Fi:

1. Keep the computer awake.
2. Run Docker:

```bash
docker compose up -d
```

3. Find the computer's LAN IP address.
4. Open this from another device on the same Wi-Fi:

```text
http://LAN_IP_ADDRESS:8080
```

This does not work when the computer sleeps and does not work reliably outside your network.

## Tunnel Option

A tunnel can make a local machine reachable from outside your home network, but the machine must stay awake.

Useful when:

- You do not want to open router ports.
- You only need access while your computer is on.
- You are testing before moving to a VPS.

Not enough when:

- You need access while the laptop is sleeping.
- You need 24/7 background prediction collection.

## Operational Notes

- Use the cloud compose file for production because it stores SQLite/cache data in a Docker volume.
- Back up the Docker volume before rebuilding or moving servers.
- Keep `ACCESS_PASSWORD` set before exposing the port to the internet.
- The background collector runs even when no browser tab is open, as long as the Docker container is running.
