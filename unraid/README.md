# NASlab Agent (formerly NZBLab-Agent) – Unraid template

Unraid Community Applications (CA) template for the **NASlab-Agent** (this folder: `unraid/` in the agent repo).

| Template | Image | What it does |
|---|---|---|
| [`nzblab-agent.xml`](nzblab-agent.xml) | `ghcr.io/tuxxler/nzblab-agent:latest` | Read-only NAS monitor for the NASlab Android app: temperatures, CPU, GPU, RAM, disk spin-ups, file index. Never changes anything on the server. |

## Install

Via the template repository:

1. Unraid › **Docker** › scroll down to **Template repositories**, add the line
   `https://github.com/Tuxxler/unraid-templates` › **Save**.
2. **Add Container** › *Template*: pick **NASlab-Agent**. Check the paths. Your pool is not called `cache`? Change both sides of *Cache pool* to your pool (e.g. `/mnt/nvme` → `/host/mnt/nvme`, read-only); this matters when shares such as appdata are “exclusive” to that pool. No pool at all: remove the row.
   Keep *Data (/config)* → `/mnt/user/appdata/nzblab-agent` (read/write): the agent stores its token and history there;
   without it you get a new token after every update.
3. **Apply.** Open the container **Logs**: the line `NZBLab-Agent Token: …` appears once, plus the certificate fingerprint.
4. App: *Settings › Server connections › NASlab-Agent* › address `https://<unraid-ip>:8099`, paste the token, *Test connection*. The agent uses its own certificate (a browser warns once; compare the fingerprint with the container log). Set up within 30 minutes after the container starts (service keys are only handed out in that window); otherwise restart the container. After keys were handed out once, a restart no longer opens the window: create an empty file `keys-unlock` in the appdata folder instead (opens it for 10 minutes).

All host paths are mounted **read-only**. Only `/config` (`/mnt/user/appdata/nzblab-agent`) is writable.
After start the agent drops root and runs as `PUID`/`PGID` (8099/100: its own number, not the one other containers such as nobody 99 use). Set `PUID=0` only if you need container names
in the "top load" list or appdata sizes of containers with strict permissions.

Once the agent is approved in Community Applications, it can also be installed via **Apps** › search *NASlab-Agent*.

Optional and off by default: SMART (`NZBLAB_SMART`), log excerpts (`NZBLAB_LOGS`, also needed for the system log in "Today"), the home-network device scan (`NZBLAB_LAN`: every 30 minutes one empty UDP packet to each address of your /24 network, reverse DNS, push for new devices; your router may report it as a port scan). The optional paths *System log* and *Docker container names* are empty by default. Map `/config` to its own folder (`/mnt/user/appdata/nzblab-agent`), never to the whole `appdata`.

Source code (free, open source), Docker/Compose files and license (GNU AGPL-3.0): <https://github.com/Tuxxler/nzblab-agent>.
