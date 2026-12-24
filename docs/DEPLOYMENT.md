# Deployment on a network

For running the gateway permanently on a Windows computer behind a reverse proxy with HTTPS. To try it out, `gateway.bat` is enough.

## 1. Requirements

- **Windows 10 or 11**, Python 3.12 or newer, 8 GB of memory recommended (two scans at the same time, at most 4 GB each)
- Windows language pack English or German with text recognition (OCR)
- Internet access only for installing the packages, not afterwards

**Windows Server:** the self-test and the automatic tests are set up to run on GitHub Actions with Windows Server. Permanent operation there and other versions
have not been tested. The self-test shows whether text recognition is available.

**Linux:** not tested and not ready for use. Text recognition (all scans and images would stay in quarantine), the memory limit and protection of the
key file by the operating system are missing there. It would need another OCR in `docguard/ocr.py` (`_engine`, `_recognize`), new thresholds with a full test run
and a container without network access.

## 2. Target setup

```
Browser / AI on the LAN ──┐
                          ├─ HTTPS 443 ─> reverse proxy ─ HTTP 127.0.0.1:8782 ─> gateway ─> encrypted store
SSL portal ───────────────┘               (same computer)
```

- The gateway still listens on 127.0.0.1 only. Only the reverse proxy with HTTPS is on the network.
- Only the **gateway** (port 8782) is made available. The **detector** (`start.bat`, port 8783) has no sign-in and must never go onto the network.

## 3. Steps

Commands in PowerShell. `C:\doc-guard-en` stands for the program folder. It should not be on the desktop or in a synchronised folder.

**Step 1: Set up and check**

```powershell
cd C:\doc-guard-en
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m docguard selftest
.venv\Scripts\python -m pytest -q
```

Both must finish without errors. The tests take several minutes.

**Step 2: Create a service account**

Run the gateway under its own Windows account without administrator rights. AI programs must not run under this account. Only then can an AI
on the same computer not decrypt the store. The account needs read access to the program folder and, as the only normal account, access to the store folder.

**Step 3: Set the environment**

| Variable | Example | Purpose |
|---|---|---|
| `DOCGUARD_GATEWAY` | `D:\gateway-data` | Store folder |
| `DOCGUARD_PUBLIC_URL` | `https://gateway.company.lan` | Address from outside. Allows the host name and restricts the cookie to HTTPS |

Without `DOCGUARD_PUBLIC_URL`, the gateway answers requests through the proxy with error 400. Neither value is a secret.

**Step 4: Start as a service**

Task Scheduler, trigger "At startup", under the service account, whether or not a user is signed in, without a time limit, with a restart on failure. It starts:

```powershell
C:\doc-guard-en\.venv\Scripts\python.exe -m docguard gateway --no-browser
```

The working folder is `C:\doc-guard-en`. `gateway.bat` is not suitable for the service because it waits for a key press after an error.

Then repeat the self-test **as a task under the service account** and redirect the output to a file. Text recognition and key protection depend on the account.

**Step 5: Reverse proxy with HTTPS**

Any common proxy will do (Caddy, IIS with ARR, nginx). Requirements:

- Pass on the `Host` header unchanged
- Allow uploads up to 55 MB
- Let the headers `Authorization`, `X-CSRF` and `Cookie` through, and do not change response headers such as `Content-Security-Policy`
- Do not log contents and access keys
- When running under a path (`/gateway/`), remove the path before passing requests on, and redirect requests without a trailing slash

Example for Caddy with its own certificate authority (not tested):

```
gateway.company.lan {
    tls internal
    request_body {
        max_size 55MB
    }
    reverse_proxy 127.0.0.1:8782
}
```

The firewall opens port 443 only, and only for the network that needs it. Port 8782 stays closed.

**Step 6: First-time setup**

At the first start, the gateway puts the file `setup-code.txt` into the store. Use it in the browser to create the first administrator, then the file is deleted. Create a second one right away: if the only administrator loses the password, there is no way back.
Complete this step before you make the gateway available in the portal.

**Step 7: Acceptance**

- [ ] Self-test under the service account without errors
- [ ] The gateway runs after a restart of the computer without anyone signing in
- [ ] Sign-in, upload, report, release and deletion work in the browser from another computer
- [ ] A file with hidden text ends up in quarantine. `tests/corpus.py` generates test files, for example `A_white.pdf`
- [ ] `http://<computer>:8782` and `:8783` cannot be reached from another computer
- [ ] An AI access key reads a released document and does not get a blocked one
- [ ] The account of the AI cannot open the store folder
- [ ] Backup and restore have been tried once

## 4. SSL portal

| Type | Assessment |
|---|---|
| **VPN tunnel** | Simplest way. The client reaches the gateway as on the LAN |
| **Reverse proxy in the portal** | Good. The portal should access the proxy of the target computer via HTTPS. `DOCGUARD_PUBLIC_URL` is the address that arrives in the `Host` header |
| **Rewritten web page (without a client)** | Uncertain, test first. Such portals change pages, cookies and headers |

What is prepared: the interface uses relative addresses only, and an automatic test runs it behind an HTTPS proxy with a path in front. It has not been tested with a real portal.

- Only **one** public address is supported. If the names on the LAN and in the portal differ, let the proxy unify the `Host` header or extend `create_app`.
- Require multi-factor authentication (MFA) at the portal. The gateway itself only has a name and password.
- A portal sign-in in front of `/v1` blocks programs and AI. Keep AI access on the LAN or set up a separate rule for it.

## 5. Connecting an AI

AI on **another computer**: Python, the package `mcp==2.4.1` and the single file `docguard/gateway/mcp_server.py` are enough there.

| Variable | Value |
|---|---|
| `DOCGUARD_URL` | `https://gateway.company.lan`, without `/v1`. Other computers via HTTPS only |
| `DOCGUARD_TOKEN` | Access key with the permission "Read", from a secret store |
| `SSL_CERT_FILE` | Only if needed: file with the root certificate of your own certificate authority |

Never write the key into configuration files, a chat or Git. AI on **the same** computer: see [GATEWAY.md](GATEWAY.md), section 2.

Create a separate access key with its own area for every AI.

## 6. Operation

- **Moving to another computer:** not possible. The store is tied to the Windows account.
- **Backup:** stop the service, copy the whole store folder, start the service. Restoring only works under the same Windows account. If an administrator resets its password,
  the data may be lost. So rehearse the procedure before real use.
- **Updating:** stop the service, back up the store, replace the program folder, install the packages, run the self-test and the tests, start the service.
- Start **only one instance** per store.
- **Data protection:** reports contain hidden text in plain text as well as personal data. Set a retention period under "Administration".
- **Lock after failed attempts:** five wrong passwords lock a name for five minutes. Anyone who knows names can cause disruption this way. Add a rate limit at the proxy.
