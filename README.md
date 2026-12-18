# Energy Chain

Cable carrier / drag chain between a fixed and a moving object: constant length, rolling 180 degree loop, live with animation.

```
Energy Chain - a cable carrier (drag chain) that folds like the real thing.

Select the fixed end, then the moving end (active), and press Create Energy
Chain (Sidebar (N) > Cable). The chain runs straight out of the fixed end,
turns through a 180 degree loop and runs back to the moving end. Its length
never changes: when the moving end travels, the loop rolls along at half the
speed, exactly like an e-chain on a machine axis.

It is built with Geometry Nodes on the chain's path, so it follows the end
objects live, in animation playback and in renders, with no scripts running.
Links are generated (two alternating link types, like real chains) or taken
from your own link object.

End pieces (mounting brackets) can be hooked onto both ends: pick your part
under End Pieces, then tell the add-on once where its pin bore is (select the
bore rim in Edit Mode > Set Hook from Selection). The part then sits on the
first and the last pin, turned like the link next to it, and moves with them.
```

**Where:** View3D > Sidebar (N) > Cable, or right-click menu with two objects selected

## Requirements

Blender 4.2 or newer.

## Install

1. Open `energy_chain.py` above and click **Download raw file**.
2. In Blender: **Edit > Preferences > Add-ons**, open the drop-down at the top right,
   choose **Install from Disk...**, pick `energy_chain.py` and tick the add-on to enable it.

## License

GPL-3.0-or-later, see [LICENSE](LICENSE).

Made by Sanket Dhone, developed with Claude Code.
