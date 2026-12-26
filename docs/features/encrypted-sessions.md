# Encrypted data on disk

Marionette encrypts two kinds of data on disk:

- **Saved API keys and sign-ins.** Always, when the system has an OS key store.
  There is no switch.
- **New chats.** On by default in the desktop app, when the system has an OS key
  store. You can turn it off. Chats that you made before v0.9.763 with the switch
  off stay plain files in `~/.pmharness`.

An encrypted chat keeps each feature. **Strict encryption** turns off the features
that keep their own plain files.

## Saved API keys

At its first start, the desktop app makes a master key and puts it in your OS
key store. The provider API keys, the sign-in tokens, and the wiki token are
then encrypted with it (`keys.json.sealed`, `auth_pool.json.sealed`,
`wiki.json.sealed`). The plain files are deleted.

**Settings > Safety > Saved API keys** shows the state:

- **Encrypted**: no plain copy stays in the Marionette folder.
- **Not encrypted**: the system has no OS key store. The files are plain, and
  only your user account can read them.
- **Locked**: the OS key store did not give the key. Allow Marionette there and
  start it again, or enter the keys again.

A terminal command such as `harness exec` cannot open the encrypted keys. Set
the key in the environment, for example `OPENROUTER_API_KEY`. The chats that a
terminal command makes are plain, because the command cannot get the master key.

Not covered: tokens that you write into an MCP server configuration
(`mcp.json`), and keys that your shell exports.

An older Marionette version cannot read the encrypted keys. After a downgrade,
enter them again. The next update keeps the newer ones.

## Encrypted sessions

### The switch

**Settings > Safety > Encrypted sessions** has the switch **Encrypt new
sessions**. It applies to new sessions only. Existing sessions do not change.

A switch that you set before v0.9.763 stays as it was: an off switch stays off,
and an on switch stays strict.

### Recovery code

The key is in the key store of this computer. If the key store is lost, encrypted
sessions stay unreadable. To prevent this, make a recovery code:

1. Open **Settings > Safety > Encrypted sessions**.
2. Select **Make a code**.
3. Save the code that Marionette shows. It shows one time only.
4. Select **I saved the code**.

With no recovery code, a lost key store gives a new key at the next start. The
old sessions then show as "Encrypted session". Marionette keeps the old wrapped
key, and uses it again if that key store comes back.

## What is encrypted

These items are encrypted for each encrypted session:

- Transcript, title, unsent draft, and compaction archive.
- Attachments, uploads, and spilled tool output.
- Session search index (it is kept in memory only).
- Todos, goal, scratch, and prompt queue.
- The diff lines that undo checkpoints record for each edit.
- Memory that an encrypted session saves. Only encrypted sessions see it.
- The continuity note of a scheduled run, when encryption is on.

These items are not encrypted:

- Your workspace files.
- Undo snapshots. Marionette keeps them as objects in the workspace's own git
  folder, and each label names the file path.
- What model providers and MCP servers receive. The model still gets the
  full conversation.
- Session metadata: the session id, workspace path, dates, and token counts.
- Unless the session is strict: the data that these features keep. Worker jobs
  and flows (their goals and results), the browser profile, the history of CLI
  pilots and CLI workers (Claude Code, Codex, Cursor), and wiki pages, skills and
  rules that you let Marionette write.

## Keys

Each encrypted session has its own key. A master key wraps the session keys.
Your OS key store keeps the master key: Keychain on macOS, the Windows
credential store, or Secret Service on Linux. A recovery code also wraps it, when
you make one.

Marionette refuses to turn on encryption when the system has no OS key store.
On Linux, the `basic_text` store does not count.

Delete an encrypted session to destroy its key on this disk. The copies of
its data on this disk are then unreadable. A backup made before the delete
still holds the wrapped key.

## Locked sessions

If the OS key store does not give the master key, encrypted sessions are
locked. They show as "Encrypted session" with no content, and new sessions
cannot start while the switch is on.

1. Open **Settings > Safety > Encrypted sessions**.
2. Enter the recovery code.
3. Select **Unlock**.

Marionette then stores the key in this system's key store again.

## Strict encryption

Turn on **Strict encryption** for new sessions that keep nothing in plain files.
These features are then off in the session:

- Flows (`run_flow`). A flow run keeps its state on disk after the run.
- The browser tool. Every session shares one browser profile.
- CLI pilots (Claude Code, Cursor CLI). These CLIs keep their own plain history.
- Wiki capture, skill and rule distill, and refine proposals.
- Nested sessions.

`run_swarm`, `run_implement`, and `run_parallel` work, with these limits:

- Workers run only on the agentic adapter. It calls the model provider over
  HTTP and keeps all job data in one job store. Marionette refuses a CLI
  adapter (Codex, Claude Code, Cursor), because the CLI keeps its own plain
  history.
- Each job gets its own store in the session's encrypted folder, not the
  shared Puppetmaster store. While the job runs, its store is plain text on
  disk. When the job ends, its result goes into the encrypted transcript and
  Marionette deletes the store.
- If Marionette stops during a job, the next start deletes the store. Delete
  the session to delete it at once.
- Workers get no browser tools.

Hooks get only the session id and `"sealed": true`, not the prompt or title.

## Limits

Encryption protects data at rest: a copy of `~/.pmharness`, a backup, a sync
folder, or another user account.

Encryption does not protect against software that runs as you while Marionette
is unlocked. On macOS, the Keychain asks you before another program reads the
master key. On Windows, a program that runs as you can ask Windows for it.
