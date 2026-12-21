---
title: How it reads a replay
nav_order: 7
---

# How it reads a replay

A replay is a header of JSON blocks and the game's packet stream (format notes
in [`heat3d_ext_wows/bigworld.py`](https://github.com/Holdi601/3DHeat-Ext-WoWs/blob/main/heat3d_ext_wows/bigworld.py)):

- The first block, in the clear: the map, the client version, the recording
  player and ship, and the roster - each player's name, ally or enemy, and
  ship number. Newer clients (15.x) add two more blocks: an empty one, and
  the recording player's account and the battle's id as text, read into
  `blockIds`. The results are not in the JSON; 15.x keeps them in the stream.
- The packet stream, zlib-compressed and Blowfish-enciphered with a key the
  game carries, which the community tools that read these files have
  published. Deciphered, it holds:
  - the engine's position updates of every ship the client could see (its
    own team throughout, enemies while spotted or near), several times a
    second while they move and less often while they do not;
  - the recording player's own ship in a packet of its own, about seven times
    a second;
  - once, at the start, the players' records as a pickled Python list. These
    say which entity in the stream is which player. Their keys are numbered,
    and the numbers change with patches, so the reader finds the keys by
    their values: the key holding the roster's names, and the key holding
    entities that have position updates;
  - the server's call telling the client a ship has sunk: victim, killer,
    cause. It is found by its shape (twelve bytes; the first two are ship
    entities; each victim appears once), not by its number;
  - each ship's damage: an array of (attacker, damage) per hit, on the ship
    hit; and its health, a property set a moment before;
  - every salvo of shells and of torpedoes the client was told of: the shell
    type, the shooter, the salvo, and each shell's or torpedo's start and
    velocity;
  - where shells ended: the shooter, a hit type, and the place of each (on
    15.x clients with more about the shell where it struck, which is skipped);
  - the chat: sender, channel, line;
  - pickled calls to the recording player: its damage statistics, updates of
    the players' records, the battle's state;
  - on 15.x clients, the battle's results at the end: a packet of its own, a
    JSON object with the battle's id, read whole into the match document's
    `results` (the game's own lists, unnamed: `commonList`,
    `privateDataList`, `playersPublicInfo` per account, ...).

Packet and method numbers that differ between the versions checked (the own
ship's packet is 43 or 44, the sinking call 76 or 83, the shells 101, 102,
126 or 127) are all found by shape - see
[`heat3d_ext_wows/stream.py`](https://github.com/Holdi601/3DHeat-Ext-WoWs/blob/main/heat3d_ext_wows/stream.py) - so a renumbering
patch does not empty the table. The numbers found are in the match document's
`decoded`.

**The pickle is untrusted data.** A replay is a file from anywhere, and a
pickle can name code to run. It is loaded with an unpickler that hands every
class or function the pickle names an inert placeholder, so it builds plain
data and nothing else. A test feeds it a pickle that calls `os.system`.

**Sinkings** have the call's exact time. Their place is where the victim was
last seen, when that was within five seconds. **The battle's start** is the
first moment any ship moves at all (ships lie still in the countdown).

Everything that is not a table row is in [the match document](match-document.md).

**What the client was told** is complete for its own team and partial for
enemies: their shots, hits and health are there while in range.

## Read by name

With the game's entity definitions for the replay's build (`scripts/entity_defs` and `scripts/entities.xml`
in your install, read in place; only the methods' and properties' names and types are kept, under
`<levels>/wows/entitydefs/<build>.json`), every call on a ship or on the recording player is decoded by its
declared types ([`entitydefs.py`](https://github.com/Holdi601/3DHeat-Ext-WoWs/blob/main/heat3d_ext_wows/entitydefs.py),
[`named.py`](https://github.com/Holdi601/3DHeat-Ext-WoWs/blob/main/heat3d_ext_wows/named.py)). The engine
numbers an entity's methods by their place: the interfaces' first, sorted by the size of their arguments, those
of no fixed size last (a longer length header after a shorter one). The definitions are used only where nearly
every call decodes and the damage, shells and shell ends agree with what the shapes find.

- **Shells:** each one's gun position, launch angle, muzzle speed (m/s), aim point and number. Older converters
  read the launch angle and speed as a direction, which pointed every shell nearly straight up.
- **Hits:** where each shell, torpedo, bomb or rocket ended and the hit type (96 penetration, 97 ricochet,
  98 citadel, 99 a hit that exploded or shattered, 100 overpenetration; 0 a torpedo's end of run, 32, 34, 64
  water). The recording player's own hits come with the game's damage per shell (`receiveShellInfo`).
- **Damage bookings** (`receiveDamagesOnShip`) are per attacker and moment: one number for a salvo's shells
  struck together, with that attacker's fire or flood tick of the same moment. The recording player's are split
  exactly; others are matched to the one hit they can be, or kept as a group, never split.
- **Fires and floods:** the ship's fire and leak flags (`burningFlags`: a bit per fire compartment, then per
  flood compartment), also in the state a ship brings when it comes into view; the Damage Control Party's use
  (`onConsumableUsed`) tells a repaired fire from a burnt-out one.
- **Modules** (`receiveHitLocationStateChange`): each module's health, state and repair time.
- **Aim and turrets:** each ship's aim bearing and distance (`targetLocalPos`), the guns' exact angles now and
  then (`syncGun`), which guns fired (`shootOnClient`, `shootATBAGuns`); turrets turn towards the aim at their
  rotation speed from the parameter table. Each shell names the barrel it left (`gunBarrelID`: the gun number
  in the low five bits, its barrel above them, the top bit set for a secondary), which puts that gun on its
  target as it fires; for secondaries, whose aim is not sent, that is all there is.
- **Aircraft:** squadrons with their waypoints, minimap positions, planes shot down and by whom.
- **Torpedoes:** launch, turns (homing) and corrections, and where they ended.
- **Bombs, rockets, skip bombs, depth charges:** where each falls.
- **The minimap:** every ship the team sees, about twice a second (11 bits a coordinate across 5,000 units,
  the heading in 256ths of a turn) - ships the client gets no position packets for, too.
- **Ranges:** the ship as fitted (`shipConfig`, the commander's skills, in the state a ship brings when it comes
  into view) and the parameter table give each range; see [`ranges.py`](https://github.com/Holdi601/3DHeat-Ext-WoWs/blob/main/heat3d_ext_wows/ranges.py).

**Motion.** Position packets come as often as the server sends them: several times a second for ships near the
recording player, once a second or less for distant ones, nothing while a ship is out of view. The table keeps
every packet as it came; a viewer interpolates between them. Pitch is 0 but for a sinking ship; roll is the heel
in a turn (up to about 4 degrees), not waves.

**Not read:**

- Ribbons, capture points and team scores (properties of entities without a definition), smoke screens (their
  own entities), the rest of a ship's properties (rudder, speed setting...).
- Two rare methods whose arguments a converter in the game streams (the guns' rotation sync, a submarine's
  pinger), counted in the match document's `decoded.named.undecoded`.
- The player records' and damage statistics' key numbers as names: the game
  numbers them, and the numbers change; they are kept as numbers.
- A shell's extra data where it struck (15.x) and the bytes after a shell's
  or torpedo's start and velocity.
- Results of clients before 15.x: their replays carry none.
- The ship number as a name: the names are in the game's own parameter
  files, not in the replay.

## How the reading was checked

The reading was checked on public replays of clients from 0.9 to 15.x, each
value against something the replay gives a second time:

- **Positions:** every ship's entity matched a roster name; headings agree
  with the direction of travel to within 0.1 rad; after its sinking, a ship
  moves less than 0.1 units. A ship lying still is updated less often.
- **Health:** each ship sunk within the client's view ends with health 0.
  About half of all hits match a fall of health in the second before; the
  rest fall together with repairs or other hits.
- **Damage against the game's own statistics:** on the newest client the
  recording player's damage read is within 0.1% of the statistics. On older
  clients the statistics are higher: the client is not sent every hit, or
  the statistics count more than hits (not resolved).
- **Shells:** a shell starts a few units from its ship's last known position
  (the guns are spread along the hull); nearly every shell's end follows,
  within a minute, a shot the client saw.

The tests build replays to the same layout, so no real replay is kept in
this repository.

**Not checked:** clients before 0.9.6, the Lesta client (Mir Korabley),
operations and scenarios beyond one, clan and ranked battles, and
which ship number is which ship.

---

Part of [3DHeat](https://github.com/Holdi601/3DHeat) ([documentation](https://holdi601.github.io/3DHeat/)). Source: [3DHeat-Ext-WoWs](https://github.com/Holdi601/3DHeat-Ext-WoWs).
