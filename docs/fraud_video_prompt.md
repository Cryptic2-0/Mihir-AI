# Fraud detection — AI video prompt pack

A 72-second explainer for the visit-selfie fraud detection API. Written for
text-to-video models that cap a clip at 8–10 seconds (Veo 3, Sora, Kling,
Higgsfield), so it is nine shots that cut together, not one prompt.

Every number below is the real one: thresholds from
[app/config.py:218-229](../app/config.py#L218-L229), cost from the measured
run, palette and rules from [design/README.md](../design/README.md).

## Before you generate

**Do not ask the model to render the numbers.** No current video model draws
"0.9634" or "FRAUD_DUPLICATE_THRESHOLD" legibly — it produces convincing
gibberish that a reviewer will read as a bug. Every prompt below asks for
*blurred, illegible UI* and every real string is added in post as an overlay.
The on-screen text is listed per shot for exactly that reason.

**Faces.** The product is selfies, but a generated recognisable face plus the
word "fraud" is a liability. Every shot below frames people from behind, in
silhouette, or crops at the shoulder. Where two selfies must be compared
on screen, use two abstract placeholder cards, not generated faces.

## Style lock — prepend to every shot

```
Style: cinematic corporate documentary, forensic dark palette. Near-black
cold ground (#0B0F12), single signal-teal accent (#2DD4BF), one warm amber
(#F59E0B) and one deep red (#EF4444) used only where stated. Anamorphic
35mm look, shallow depth of field, subtle film grain, no lens flare.
Camera: slow deliberate moves only — dolly, push-in, orbit at walking pace.
Lighting: low-key, screen-lit faces, hard rim light from one side.
Aspect 16:9, 24fps, colour-graded cool with crushed blacks.
```

```
Negative: text, letters, numbers, watermarks, logos, UI labels, subtitles,
captions, distorted hands, extra fingers, recognisable faces in close-up,
stock-photo smiling, handshake imagery, glowing blue "AI brain", circuit-board
overlays, hexagon grids, floating binary, lens flare, whip pans, zoom punches.
```

## Shot list

### Shot 1 — The field visit (0:00–0:08)

```
A sales rep stands in the dust at the edge of an unfinished concrete building
site in rural India, late afternoon, low golden sun raking across rebar and
stacked brick. Seen from behind over the shoulder; face never visible. He
raises a phone at arm's length to take a selfie. The phone screen is the
brightest object in frame. Slow dolly-in from three metres to one metre,
settling as his thumb touches the shutter. Ambient heat haze, fine dust in
the backlight.
```

Overlay: `Every field visit ends with one selfie.`

### Shot 2 — Volume (0:08–0:16)

```
Macro push-in on a phone screen showing an upload progress arc completing,
then hard cut to a wide overhead shot of a dark operations room: a single
analyst, back to camera, in front of a wall of screens showing a dense grid
of thousands of small photo thumbnails scrolling upward too fast to read.
The grid is the only light source. Camera cranes slowly up and back until
the analyst is small in frame.
```

Overlay: `59,000 of them. Nobody can check that by eye.`

### Shot 3 — The forgery (0:16–0:24)

```
Two identical phone screens side by side on a dark desk, lit only by
themselves, each showing the same blurred photograph of a construction site.
Slow lateral dolly right, revealing they are the same image twice. One screen
flickers once. Deep red accent light creeps in from frame left across the
desk surface as the camera settles. No text on the screens — blurred,
unreadable UI only.
```

Overlay: `The same photo, submitted twice. Different day. Different dealer.`

### Shot 4 — Becoming a vector (0:24–0:32)

```
Abstract macro: a photographic image on a dark surface dissolves into a
dense field of thousands of tiny teal points suspended in black volumetric
space, like a star field with depth. Camera orbits the point cloud slowly,
parallax revealing it is three-dimensional. Points drift and settle into a
stable constellation. Cold, precise, no glow bloom, no circuitry.
```

Overlay: `Each image becomes a 3,072-number fingerprint.`

### Shot 5 — Nearest neighbour (0:32–0:40)

```
Continuing in the same black point-cloud space, one bright teal point enters
from frame right and drifts inward. The camera tracks it. As it slows, a
handful of nearby points brighten in sequence, nearest first, each connected
to the newcomer by a thin taut line that draws itself. One line stays lit and
turns amber. Everything else dims. Slow push-in on the amber pair.
```

Overlay: `And the database is asked one question: what already looks like this?`

### Shot 6 — Four stages (0:40–0:50)

```
Camera pulls back from the point cloud to reveal it sitting inside the first
of four dark vertical panels arranged left to right in deep space, like
frames of a contact sheet standing in a void. The camera dollies laterally
past all four. Panels one and two stay cold and unlit. Panel three ignites
amber from its leading edge. Panel four stays cold. The lateral move never
stops or reverses.
```

Overlay, timed to the pass — four lines, one per panel:

```
1  Same user, same 100 m          ·  duplicate at 0.95
2  Same user, somewhere else      ·  reused at 0.90
3  Another user within 500 m      ·  shared at 0.90
4  Anything in the corpus         ·  near-duplicate at 0.95
```

### Shot 7 — The map (0:50–0:58)

```
Top-down view of a dark stylised map surface, coastline and road geometry
etched in faint teal on near-black. Two small markers pulse in different
places, far apart. A thin arc draws between them across the map. A soft
circular radius ring expands from one marker and stops. Camera descends
slowly toward the map plane, no rotation.
```

Overlay: `Two users. 400 metres apart. The same photograph.`

### Shot 8 — The verdict (0:58–1:06)

```
Over-the-shoulder from behind a seated reviewer in a dark room, screen-lit,
face not visible. On the monitor, two photographic cards sit side by side at
identical size on a near-black interface — deliberately symmetric, no crop,
no zoom on either. A horizontal meter bar beneath them fills from left, its
fill turning from cold teal to deep red as it crosses a small tick mark near
the right end. The reviewer leans in. Camera pushes in past their shoulder
onto the meter. Everything else in the room falls to black.
```

Overlay: `0.9634 against a 0.95 bar. Flagged — and still stored, because the recycled selfie is the evidence.`

### Shot 9 — Close (1:06–1:12)

```
Slow pull-back from the red meter until the whole dark interface is a small
rectangle of light in a black frame, then the light contracts to a single
teal point centred in black and holds, perfectly still.
```

Overlay: `Visit Verification · $0.0028 per image · a decision in seconds`

## Narration script

Read flat and unhurried, no upsell. Roughly 135 words at 115 wpm fits 72s.

> Every field visit ends with one selfie. Fifty-nine thousand of them a month —
> nobody can check that by eye.
>
> So some of them get recycled. The same photograph, submitted twice, on a
> different day, for a different dealer.
>
> Every image becomes a three-thousand-number fingerprint, and the database is
> asked one question: what already looks like this?
>
> Four checks run on every submission. Has this user posted this picture here
> before. Did they use it somewhere else. Is somebody else nearby posting the
> same one. Does anything at all in the corpus match it almost exactly.
>
> All four always run, so a clean result is a checked result — not a skipped one.
>
> Two users, four hundred metres apart, the same photograph. Flagged, and still
> stored — because the recycled selfie is the evidence.

## Music and sound

```
Sparse electronic score, single sustained low drone, sub-bass pulse on the
cut into each new shot. No melody until shot 6. One rising note under the
four-panel pass that resolves on shot 8. Diegetic: dust and wind in shot 1,
a single soft camera-shutter click at 0:07, silence under shot 9.
```

## Accuracy rules for the edit

These are the ways this video would end up lying. Keep them.

- **High similarity is the bad result.** The severity ramp runs cold to hot as
  the score rises. Never colour a high score green.
- **Colour means verdict, nothing else.** Red is `duplicate`, amber is `alert`,
  teal is `clean`. Do not use red for a transition, an error, or emphasis.
- **A score never appears without its threshold.** `0.9634` alone is
  meaningless on screen; `0.9634` against the `0.95` tick is the finding.
- **Both evidence images are the same size, uncropped.** Any asymmetry in
  shot 8 is a thumb on the scale.
- **All four stages are visible in shot 6**, including the two that did not
  fire. A collapsed list would make "checked and clean" look like "not checked".
- The system **flags; it does not block.** Shot 8's line says stored, not
  rejected. There is no accept/reject action in the product yet.

## Variants

**30-second cut:** shots 1, 3, 5, 6, 8. Drop the point-cloud build (shot 4)
and the map (shot 7); narration reduces to the first, third and last
paragraphs.

**Silent social cut (9:16):** reframe shots 1, 3, 6, 8 vertically — all four
are centre-weighted and survive the crop; shots 2 and 7 do not. Overlay text
becomes the whole narration, one line per shot, held 2.5s each.
