---
title: Home
nav_order: 1
---

# 3DHeat World of Warships replays

**What is it?** World of Warships can save every battle you play as a replay
file. This tool turns those files into a table and a match document (the
battle's summary) that the
[3DHeat viewer](https://holdi601.github.io/3DHeat/) shows in 3D: where every
ship sailed, fired and was hit.

**Why would I use it?** To watch a battle again from above, every ship at
once; to see heatmaps of where you and others sail, fight and sink over
hundreds of battles; to see where shells and torpedoes went; or to read a replay with your own scripts, since the
output is plain Parquet and JSON. With the game installed it also writes
every map as a 3DHeat level (islands, sea floor, rocks, buildings, the sea),
on which your replays sail exactly where they did: see [Maps as levels](maps.md).

**Example:** one replay file in, a table and a match document out:

![From a replay to the 3DHeat viewer](assets/img/pipeline.svg)

## Quick start

You need Windows, Python 3.10 or later ("Add python.exe to PATH" ticked in its
installer) and World of Warships with replay recording switched on: `isReplayEnabled`
in the game's `preferences.xml`, or the game's own setting where it has one (the
game then saves each battle in the `replays` folder of its install); no Git.
New to the command line? Read [Before you start](before-you-start.md) first.

```bash
python -m pip install https://github.com/Holdi601/3DHeat-Ext-WoWs/archive/refs/tags/v0.1.0.zip
heat3d-wows-replay "C:\Games\World_of_Warships_EU\replays" -o out
```

You should see one line per replay, ending in the file it wrote:
`... -> out/<map>/<match>.parquet`. Next to it are `<match>.match.json` (the
match document) and `<match>.messages.parquet`. Run it again later and only
the new replays are converted.
Replays name only your own ship; `--ship-names names.json` (a JSON file
`{"<shipId>": "<name>", ...}`) names the others.

Then open the files in the [3DHeat viewer](https://github.com/Holdi601/3DHeat#quick-start):
download it (**Code -> Download ZIP**, unpack), double-click `start.bat` (it
offers to install Node.js when it is missing and opens `http://127.0.0.1:5273`),
then **Source -> Files...** and pick the `<match>.parquet` files (or drop them on
the Source panel) for the Heatmap tab; for the battle itself, the **Match** tab's
**Load match files...** and the `<match>.match.json`
([Match analysis](https://holdi601.github.io/3DHeat/match-analysis.html)).
Everything stays on your machine.

When a new release is out, the tool says so when it starts and offers to
update itself.

## This documentation

| Page | What it covers |
|---|---|
| [Before you start](before-you-start.md) | Python, a terminal, and what success looks like |
| [Installing](installing.md) | install, check, updates |
| [Converting replays](converting.md) | step by step, every option, messages, exit status |
| [The table](table.md) | every column and event of `<match>.parquet` |
| [Aim and dispersion](aim.md) | each volley's aim, spread, target and whether a miss was the aim or bad luck |
| [The match document](match-document.md) | every key of `<match>.match.json` |
| [How it reads a replay](how-it-reads.md) | the format, and how the reading was checked |
| [Completeness](completeness.md) | the sidecar and the self-check |
| [Terms and licence](terms.md) | what it reads, licence, sources |
| [Command reference](cli-reference.md), [Column list](columns.md) | generated from the code |

## Part of 3DHeat

This converter is one of the tools of [3DHeat](https://github.com/Holdi601/3DHeat),
a realtime 3D telemetry and replay viewer ([documentation](https://holdi601.github.io/3DHeat/)).
The viewer opens the table in its Heatmap tab and the match document in its
Match tab. It can pack a match's files into one file:
[One file a match](https://holdi601.github.io/3DHeat/container.html). What every
converter must keep: [Converters keep everything](https://holdi601.github.io/3DHeat/converters.html).

Each game reader is its own small project with its own licence file, releases
and issue tracker, so it can be installed, updated, maintained - or withdrawn
on a rights holder's request - on its own, without affecting the viewer or the
other tools. The Watcher runs this converter when it is installed and works
without it. What the converter reads: [Terms and licence](terms.md).

| Tool | What it does | Source | Documentation |
|---|---|---|---|
| 3DHeat viewer | shows the data in 3D: heatmaps, replays, race analysis | [3DHeat](https://github.com/Holdi601/3DHeat) | [site](https://holdi601.github.io/3DHeat/) |
| GameFiles | courses and levels out of the files games ship | [3DHeat-GameFiles](https://github.com/Holdi601/3DHeat-GameFiles) | [site](https://holdi601.github.io/3DHeat-GameFiles/) |
| GameCapture | lap telemetry, and levels rebuilt from gameplay video | [3DHeat-GameCapture](https://github.com/Holdi601/3DHeat-GameCapture) | [site](https://holdi601.github.io/3DHeat-GameCapture/) |
| Unreal Exporter | an Unreal Editor plugin that exports a level | [3DHeat-UnrealExporter](https://github.com/Holdi601/3DHeat-UnrealExporter) | [site](https://holdi601.github.io/3DHeat-UnrealExporter/) |
| CS2 | Counter-Strike 2 demos and maps | [3DHeat-CS2](https://github.com/Holdi601/3DHeat-CS2) | [site](https://holdi601.github.io/3DHeat-CS2/) |
| Watcher | records what games publish while you play | [3DHeat-Watcher](https://github.com/Holdi601/3DHeat-Watcher) | [site](https://holdi601.github.io/3DHeat-Watcher/) |
| War Thunder replays | `.wrpl` replays and War Thunder levels | [3DHeat-Ext-WarThunder](https://github.com/Holdi601/3DHeat-Ext-WarThunder) | [site](https://holdi601.github.io/3DHeat-Ext-WarThunder/) |
| World of Tanks replays | `.wotreplay` replays | [3DHeat-Ext-WoT](https://github.com/Holdi601/3DHeat-Ext-WoT) | [site](https://holdi601.github.io/3DHeat-Ext-WoT/) |
| World of Warships replays | `.wowsreplay` replays and maps as 3D levels | [3DHeat-Ext-WoWs](https://github.com/Holdi601/3DHeat-Ext-WoWs) | [site](https://holdi601.github.io/3DHeat-Ext-WoWs/) |
| Squad demos | Squad server demos | [3DHeat-Ext-Squad](https://github.com/Holdi601/3DHeat-Ext-Squad) | [site](https://holdi601.github.io/3DHeat-Ext-Squad/) |
| DCS maps | DCS World maps as 3D levels | [3DHeat-Ext-DCS](https://github.com/Holdi601/3DHeat-Ext-DCS) | [site](https://holdi601.github.io/3DHeat-Ext-DCS/) |
| IL-2 maps | IL-2 Great Battles maps as 3D levels | [3DHeat-Ext-IL2](https://github.com/Holdi601/3DHeat-Ext-IL2) | [site](https://holdi601.github.io/3DHeat-Ext-IL2/) |
| Dota 2 map | the Dota 2 map from your own install as a 3D level | [3DHeat-Ext-Dota](https://github.com/Holdi601/3DHeat-Ext-Dota) | [site](https://holdi601.github.io/3DHeat-Ext-Dota/) |
| Dota 2 replays | Dota 2 replays | [3DHeat-Ext-DotaReplay](https://github.com/Holdi601/3DHeat-Ext-DotaReplay) | [site](https://holdi601.github.io/3DHeat-Ext-DotaReplay/) |
| Riot replays | League of Legends and VALORANT replays (what they carry unencrypted) | [3DHeat-Ext-Riot](https://github.com/Holdi601/3DHeat-Ext-Riot) | [site](https://holdi601.github.io/3DHeat-Ext-Riot/) |
| Forza maps | Forza courses, races and cars from your own install | [3DHeat-Ext-Forza](https://github.com/Holdi601/3DHeat-Ext-Forza) | [site](https://holdi601.github.io/3DHeat-Ext-Forza/) |
| Battlefield maps | Battlefield levels (Frostbite) as 3D levels | [3DHeat-Ext-Battlefield](https://github.com/Holdi601/3DHeat-Ext-Battlefield) | [site](https://holdi601.github.io/3DHeat-Ext-Battlefield/) |
| BeamNG maps | BeamNG.drive courses | [3DHeat-Ext-BeamNG](https://github.com/Holdi601/3DHeat-Ext-BeamNG) | [site](https://holdi601.github.io/3DHeat-Ext-BeamNG/) |
| AC Rally maps | Assetto Corsa Rally stages as courses | [3DHeat-Ext-ACRally](https://github.com/Holdi601/3DHeat-Ext-ACRally) | [site](https://holdi601.github.io/3DHeat-Ext-ACRally/) |
| Reforger maps | Arma Reforger worlds (Enfusion) as 3D levels | [3DHeat-Ext-Reforger](https://github.com/Holdi601/3DHeat-Ext-Reforger) | [site](https://holdi601.github.io/3DHeat-Ext-Reforger/) |
| R6 replays | Rainbow Six Siege match replays | [3DHeat-Ext-R6](https://github.com/Holdi601/3DHeat-Ext-R6) | [site](https://holdi601.github.io/3DHeat-Ext-R6/) |

---

Source: [3DHeat-Ext-WoWs](https://github.com/Holdi601/3DHeat-Ext-WoWs).
