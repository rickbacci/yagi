# Changelog

## 0.1.10

- Live English captions stay with the picture. A short read that starts off a packet boundary is kept until the boundary is known, instead of being handed to the player unfiltered, and a write to the player that fails parses those bytes again. Field 2 pairs are blanked with the valid bit clear, so the decoder does not treat them as captions and wait for a later cue.

## 0.1.9

- The checkout no longer includes agent instructions, the Cursor ignore list, or a setup hook. `scripts/dev-setup.sh` remains the explicit opt-in for a developer machine.

## 0.1.8

- A capture that reaches its deadline stops reading, even when a descendant still holds the pipe open. The drain is non-blocking and uses the time still left.
- Cleanup reads `/proc/<pid>/stat` as bytes and takes the fields after the last `)`. A process name that is not UTF-8 cannot abort that sweep.
- Descendants that were signaled are reaped by the capture process. A zombie is gone before capture returns when the container's PID 1 does not wait.

## 0.1.7

- Scan, the Guide read, and the adapter check talk to the tuner directly. A new install is plugin add, enable, put it on the bar, and restart the shell.
- A scan that stops early says why and leaves the status finished. A recording that already holds the tuner is named when Scan is pressed. A status whose scan process is gone is cleared the next time it is read.
- The picture places itself: bottom right, one third of the monitor tall, 16:9. A Hyprland rule is not required. An older rule that pins class `yagi` still blocks fullscreen.
- The first time you open the Guide with channels and no listings, it reads once. Refresh, next to Grid and Shows, reads again. Neither starts the record timer.
- `yagi install` stays optional. It keeps the Guide fresh and starts scheduled and series recordings. Watch, pause, and record-now work without it.
- `yagi signal check favorites` and `all` tune each tower once and append the block to `~/.config/yagi/signal-log.txt`, so the next antenna move can be compared. `--note` stores where the antenna was. The picture starts in English when the station sends it. `a` selects the other language, and the next station starts in English again.
- When Comskip crashes, the log says it crashed instead of saying it found no breaks.

## 0.1.6

- Guide search is as tall as the Grid and Shows buttons. The field was only the text line, so its padding clipped the glyphs once the text size was larger than the default.
- The Shows list builds only the rows on screen. A month of history is a few thousand shows, and building every row made search slow.
- Channel up tunes 19.10 by its own name. 19.1 and 19.10 share the tune name WOIO-HD, and channel up was staying on the first one.

## 0.1.5

- A missing `fuser` is treated as busy. The library size cap will not delete the recording you are watching when it cannot tell which files are open.
- Theme colors stay the shell colors on Qt 6.12. QtQuick's new Color helper would otherwise hide them, so the palette is read as `C.Color` from `qs.Commons`.
- Tests: the bar is instantiated with Qt 6 against a checked-in Omarchy stub, and that load fails on the 0.1.1 widget that put a hover handler in the keyboard panel.

## 0.1.4

- The bar widget loads again. Guide search imports Quickshell and Quickshell.Io, which provide Process and StdioCollector. Without those imports the shell rejected the page.

## 0.1.3

- Guide search is not an editable text field until you open it. While it is open it stays read-only to Qt, so a foreign clipboard cannot stall the shell. Paste is capped and timed out. The search text stays off the command line.

## 0.1.2

- The bar widget loads again. The hover handler sits on the key catcher. KeyboardPanel only accepts items, and a handler placed there stopped the plugin from loading.

## 0.1.1

- The Guide grab runs as its own user service, so the record timer exiting no longer kills it.
- A dvbv5 audio or video PID with several numbers (for example `52 53`) no longer aborts the rest of the towers.
- An empty Guide read is not counted as success. The reason is in the journal and `guide_status.json`, and the next try waits.
- Opening the Guide with no current listings starts a refresh when a tuner is free, and says so when one is not.
- An empty Favorites list says to open All and star a channel. The channel filter is remembered.
- Marking ads on a finished recording runs as its own user service, so the timer cannot kill Comskip or ffmpeg. The unit name is a random id, with no show title, channel, or file path.
- `f` or a double-click in the picture fullscreens it. Esc, `f`, or another double-click returns to the small pinned window. The Hyprland rule must not pin that window.
- 1080i and 480i are deinterlaced. Progressive 720p is left alone. `i` shows player stats.
- The channel, Guide, and recordings highlight clears when the pointer leaves the row or the panel.
- The picture opens at the volume and mute it had when it last closed. The first open is unmuted at normal volume.
