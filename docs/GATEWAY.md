# Gateway

Documents reach an AI only as scanned, released text. The AI receives neither the file nor the scan report.

```
Person or program ──> intake ──> scan ──> nothing suspicious ──> released ──> REST / MCP ──> AI
                                  └──> suspicious or not scannable ──> quarantine ──> a person decides
```

## 1. Setting up

1. Start `gateway.bat`. The window shows a setup code. Until setup is complete, it is also in `setup-code.txt` in the store.
2. In the browser (<http://127.0.0.1:8782/>), use this code to create the first administrator.
3. Under "Administration", create an access key with the permission "Read". The key is shown only once.
4. Store the key safely, see section 2.

The gateway runs as long as the window is open.

## 2. Connecting an AI (MCP)

Save the key once, in the project folder. The input stays hidden, and the key is stored for your own account with Windows DPAPI:

```powershell
powershell -ExecutionPolicy Bypass -File .\mcp-start.ps1 -Save
```

Entry for a program that supports MCP. `PROJECT` is the folder with `gateway.bat`:

```json
{
  "mcpServers": {
    "doc-guard-gateway": {
      "command": "powershell",
      "args": ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "PROJECT\\mcp-start.ps1"]
    }
  }
}
```

Use `-Name` to keep several keys apart, both when saving and in the entry. If you already use a secret store, start
`python -m docguard mcp` with the environment variable `DOCGUARD_TOKEN` instead. Never write the key into the configuration in plain text.

The storage location does not protect against programs that may run commands under the same Windows account. However, the key can only read released texts.

| Tool | Purpose |
|---|---|
| `list_documents(offset)` | Released documents of the area |
| `read_document(document_id, part)` | Visible text, in parts of 40,000 characters |

Both tools are read-only. Submitting via MCP is missing on purpose: the AI would already need to have the unscanned file.

**Important:** The gateway only protects you if the AI has no other way to reach the originals. Do not also upload files to the chat, and
do not keep them in folders the AI program can access.

## 3. REST

Address `http://127.0.0.1:8782`, header `Authorization: Bearer <key>`.

| Request | Permission | Result |
|---|---|---|
| `POST /v1/documents` (field `file`) | Submit | 202 with `id` |
| `GET /v1/documents?offset=0` | both | Submit: own documents with state. Read: released documents of the area |
| `GET /v1/documents/{id}` | both | State or details |
| `GET /v1/documents/{id}/text` | Read | `text` and details |

Errors: 401 invalid key, 403 permission missing, 404 not found, 413 too large, 415 file type not allowed, 429 too many waiting documents. With "Read", unknown documents,
documents of other areas and blocked documents look the same (404).

## 4. States

| State | Meaning | Text for the AI |
|---|---|---|
| `waiting`, `running` | Not scanned yet | no |
| `quarantine` | Suspicious or not scannable, a person decides | no |
| `released` | Automatically for "Cleared" and "Cleared with note", otherwise by a person | yes |
| `rejected` | Blocked by a person | no |

Every decision needs a reason. A release can be withdrawn, texts that have already been fetched cannot. "Scan again" blocks immediately and
scans with the current rules. After a crash, open scans are repeated at the next start.

If the visible text itself is an instruction to an AI, it reaches the AI after a person releases it. That is why the interface shows exactly this text beforehand.

## 5. Roles and areas

| Role | May |
|---|---|
| Reader | View released documents and their text. No reports, no hints about blocked documents |
| Reviewer | Upload, view documents, decide, overview, text check, CSV list, download originals (recorded in the audit log) |
| Administrator | In addition: delete, manage users, access keys and options, check the system, read and download the audit log |

Areas separate the access of programs and AI, for example `HR` and `Purchasing`. A user without areas sees everything.
With areas, the limit applies everywhere: list, report, decision, upload, overview and CSV. Documents of other areas look as if they did not exist.

**Options** (Administration, "Rules and options"). They can only make releases stricter, never looser:

| Option | Effect |
|---|---|
| Four-eyes release | Two different people have to approve. Scanning again discards the first approval |
| Areas without automatic release | Every document waits for a person |
| Custom search terms | A match in the visible text or file name holds the document back |
| Largest file, file types | Limits the intake (413, 415) |
| Retention | Deletes decided documents after the period |

Bulk actions exist for rejecting, scanning again and deleting. Releasing works only one by one, on purpose. Access keys can have an expiry date.

**Sign-in through a portal.** If `DOCGUARD_PORTAL_KEY` is set (a file with at least 32 characters), the gateway accepts the header `X-DocGuard-Portal`:
`v1:time:person:role:HMAC-SHA256`. Person is `{"id","name"}` in Base64url, role is 1 reader, 2 reviewer, 3 administrator. The signature covers
`v1\ntime\nperson\nrole\nMETHOD\npath?query` and is valid for 60 seconds. An invalid header is rejected with 401 and never falls back to the gateway's own sign-in.
The portal sets the role with every request, the gateway sets areas and locks. Anyone who can read the key can pose as anyone.
`DOCGUARD_PORTAL_HOME` sets the target of the link "Back to portal". Without it, the link is missing.

## 6. Security

**In place**

- Originals, reports and texts are stored in `%LOCALAPPDATA%\doc-guard-en\gateway` (change it with `DOCGUARD_GATEWAY`), encrypted with AES-256-GCM.
  Windows DPAPI ties the key to the Windows account. File names, areas, reasons and the audit log are not encrypted. They are in `gateway.db`.
- The output folder and the originals are separate. REST and MCP only read the output.
- Passwords are stored as scrypt hashes, access keys and sessions as SHA-256 hashes. Five failed attempts lock a name for five minutes.
- Protection against other websites through a `SameSite` cookie, a CSRF header and a host name check. The service listens on 127.0.0.1 only, and HTTPS is required from outside.
- Control, direction and invisible characters are removed before output. Suspicious file names are replaced.
- The scan process has at most 4 GB of memory, may start hardly any child processes, ends together with them after 15 minutes and
  blocks network connections at the Python level.
- The audit log is chained and sealed. Later changes and gaps are noticed.

**Limits**

- A program that runs under the same Windows account and may run commands could decrypt the store. This includes AI agents with
  command line access. For real separation, run the gateway under its own Windows account or on its own computer.
- During the scan, the file is briefly unencrypted in the temp folder.
- The scan process is not a container. A vulnerability in one of the libraries could bypass its limits, including the network block.
- If the most recent entries at the end of the audit log are deleted, this is not noticed.
- No TLS of its own. Operation on a network needs a reverse proxy with HTTPS, see [DEPLOYMENT.md](DEPLOYMENT.md).
- All gaps of the scan apply here too, see [TECHNICAL.md](TECHNICAL.md), section 12.

## 7. Backup and deletion

A backup needs the whole folder and can only be opened with the same Windows account. Without `key.dat`, the contents are lost.

Automatic deletion is off by default. Under "Administration" you can set a period for released and rejected documents. The audit log is kept
and contains the ID, the time, user names and reasons.

## 8. Structure

| File | Task |
|---|---|
| `docguard/gateway/vault.py` | Encrypted files |
| `docguard/gateway/store.py` | Database, states, users, access keys, audit log |
| `docguard/gateway/server.py` | Interface and REST |
| `docguard/gateway/portal.py` | Signed sign-in through a portal |
| `docguard/gateway/mcp_server.py` | MCP server, knows REST only |
| `docguard/gateway/static/` | Review interface |
| `docguard/cage.py` | Limits of the scan process |
