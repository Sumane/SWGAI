# Storage drive won't mount after an unplanned restart (28 Nov 2026)

## What happened
- The PC (marc-Agentic, Ubuntu) restarted on its own some time between about 22:35 and 23:15. The cause isn't known yet.
- After the restart, llama-server, which serves Qwen3.8-27B to the DeepSeek harness agent, didn't come back. Both GPUs were nearly empty (15 MB and 738 MB used) and no llama-server process was running.
- **Root cause:** the 3.6 TB hard drive holding the models, `/mnt/storage`, didn't mount, so `run.sh` had no model to load.

## The drive
- Partition **/dev/sdb2**, NTFS, label "New Volume", UUID `040037C60037BD8C`.
- fstab entry:
  `UUID=040037C60037BD8C /mnt/storage ntfs3 defaults,uid=1000,gid=1000,umask=0022,nofail,x-systemd.device-timeout=10 0 0`
- Something else depends on it: `/mnt/storage/linux-maildata.img` is loop-mounted at `/mnt/maildata` (the email agent's data).
- `sudo mount /mnt/storage` fails with "wrong fs type, bad option, bad superblock on /dev/sdb2…".
- **Most likely reason:** the unclean shutdown left the NTFS volume marked dirty ("in use"), and the `ntfs3` driver won't mount a dirty volume read-write. To confirm: `sudo dmesg | grep -i ntfs | tail -5`.

## Temporary fix (read-only, safe)
```
sudo mount -t ntfs3 -o ro,uid=1000,gid=1000 /dev/sdb2 /mnt/storage
# if ntfs3 still refuses:
sudo mount -t ntfs-3g -o ro /dev/sdb2 /mnt/storage
ls /mnt/storage | head
cd ~/AI/serve 2>/dev/null || cd ~/AI; ./run.sh    # then press Retry in the agent
```
- llama-server only reads the model, so read-only is fine for it.
- While the drive is read-only, nothing can be written to it, and `/mnt/maildata` (email) stays down.
- **Don't** use the ntfs3 `force` option or `ntfsfix` to get it read-write. Both can make things worse if it was cut off mid-write.

## Proper fix
1. Boot into Windows and run `chkdsk X: /f` on "New Volume" (whatever letter Windows gives it). That clears the dirty flag and repairs anything left half-written.
2. Also check that Windows **Fast Startup** is off. If it's on, Windows leaves NTFS drives in a hibernated state that Linux also refuses to mount.
3. Back in Linux, `sudo mount /mnt/storage` should work normally again.

## Still to find out
1. **Why the PC restarted.** Run:
   ```
   journalctl --list-boots | tail -3
   journalctl -b -1 -n 60 --no-pager
   journalctl -b -1 -p warning --no-pager | tail -40
   last -x | head -8
   ```
   - If the previous boot's log just stops, with no clean shutdown, that points to power or hardware. The PSU is new and the 3060 was only recently added, and at the time the PC was running the game, the depth model and the 27B model together.
   - If the log shows an orderly reboot, look at unattended-upgrades: `grep -i reboot /var/log/unattended-upgrades/*.log` and `grep -ri Automatic-Reboot /etc/apt/apt.conf.d/`.
2. **How llama-server autostarts.** There's no systemd unit called llama*. Check `ls ~/.config/autostart`, `crontab -l | grep reboot`, and `systemctl list-unit-files | grep -iE "magnus|qwen|serve"`.
   - Once the drive mounts reliably, it should come back by itself.
   - Worth adding a check to `run.sh`: wait for `/mnt/storage` to be mounted, with a clear error if it isn't. Then a missing drive shows up as an obvious message rather than a server that silently never started.
