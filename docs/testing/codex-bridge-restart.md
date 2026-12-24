# Codex topics after a restart of the bridge alone, by hand

After a restart of the bridge that keeps the Codex daemon, every Codex topic answers its next
message without a `!status` (#1646; SPEC §7.8.1, §8.4, §8.6). Checked by hand on a test VM: the
daemon closes the threads the old bridge left idle about a minute after it left, so the check needs
idle topics and a minute's wait, and whether a reopen meets a closing thread depends on how many
sessions the store holds. On 2026-12-23, with about 1,790, it did after four stops of a few
seconds, and after two other restarts it did not.

Run it again for a release that moves Codex's pin (`src/zab/pins.py`): the bridge knows the refusal
by its words, read from 0.177.3's log. If a later Codex words it otherwise, step 2 shows
`Session recovery failed: RpcError method=thread/resume …` with the new words.

1. As the test user, in ten new topics: `@codex say hello in one line`. Wait for each `✅`.
2. On the VM, as `agent`, restart the bridge and read its journal two and a half minutes later:

   ```bash
   systemctl --user show -p MainPID codex-app-server.service
   date -u; systemctl --user restart zab.service; date -u
   sleep 150
   systemctl --user show -p MainPID codex-app-server.service
   journalctl --user -u zab.service --since -4min -o short-precise --no-pager \
     | grep -E 'Connected: |is closing thread|Session recovery failed|Waited '
   ```

   Expected: the same `MainPID` twice, and no `Session recovery failed` line. Each line
   `Codex is closing thread <id>: opened without resuming it` is a session that would have failed
   before #1646. **With none of these, the run shows nothing about the fix:** do step 1's messages
   again in the same topics, so that their threads are loaded, and repeat this step.

   Wait out the two and a half minutes before any other restart. One that comes while a thread is
   still closing from the restart before gives `Session recovery failed: SessionRefused`, and that
   topic then needs a `!status`, once the thread has closed.
3. In each of the ten topics: `@codex say hello again in one line`. Expected: `✅` in each, with no
   `⚠️` line and no `!status` sent.
4. For the wait itself, repeat steps 1 and 2 without the `sleep`, watch the journal with
   `journalctl --user -u zab.service -f`, and send a message at once in a topic whose thread (its ID
   ends the `codex resume` line of the topic's `!session`) an `is closing thread` line names. Expected: the message is
   answered, and the journal has one of these:

   | Journal | What it means |
   |---|---|
   | `Waited <n> s for thread <id> to close: closed` | the wait worked: the message came while the thread was still loaded. Note the `n`: on 2026-12-23, eight waits took 2.0 to 2.2 s |
   | no `Waited` line for that thread | it had closed before the message came: the wait wasn't exercised. Repeat |
   | `… to close: not closed` | 30 s weren't enough. The topic says why (`Codex thread is already loaded …`), and a `!status` once the thread has closed runs the message |
   | `… to close: unknown, its read was refused` | a failure of its own, whatever the `n`: Codex refused `thread/read` |
