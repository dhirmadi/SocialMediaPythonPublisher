# Caption sample: baseline vs current (#146)

Baseline: `636cb9a` — that commit's own code and prompts, run in a subprocess.
Current: the working tree.

**One asymmetry, deliberate and unavoidable:** a pre-#93 baseline cannot take
image bytes, so its half is given a `data:` URL, which that code only accepts
with `vision_max_dimension = 0` (above 0 it downloads the URL) and with the
quality-escalation fallback off (it retries by downloading). So the baseline
sees the full-size original where the current side sees a 1024px re-encode.
With the default `vision_detail="low"` the practical difference is small, but
it is not nothing.

- **Tells (baseline)** / **Tells (current)** are the PUB-049 tells-lexicon hit rate for that
  one caption: 1.00 means it uses at least one stock AI-caption phrase, 0.00 means none.
- **Cosine (baseline)** / **Cosine (current)** are the PUB-049 TF-IDF bigram cosine between
  that caption and the captions already produced on the SAME side for earlier images. These
  are the #82 evidence: if the current column is consistently lower, the captions repeat
  themselves less across images. The first image has no history yet, so both read as —.

| Image | Platform | Baseline caption | Current caption | Tells (baseline) | Tells (current) | Cosine (baseline) | Cosine (current) |
|---|---|---|---|---|---|---|---|
| `150525_FL_.jpg` | email | I remember the soft light on your skin, the coarse rope crossing it. The camera held those lines, but missed the small shift in your breathing while I stood close and watched. | The camera did not catch the dry rasp of the rope against smooth skin, or the quiet between breaths. I saw the lines cross your torso; I remember how carefully they held their shape. | 0.00 | 0.00 | — | — |
| `150525_FL_.jpg` | telegram | You stand close to me, arms resting at your sides. The compact knots press in a vertical line down the center of the harness. I feel each one hold against the skin beneath the quiet light. | A small turn at the corner of the mouth meets the taut rope across the torso. I remember the gentle pull against the skin while the light warmed one shoulder. | 0.00 | 0.00 | — | — |
| `150525_FL_3679.jpg` | email | I saw the rope fibers catch the light against the dark, but the camera missed their roughness beneath my fingers and the small change in the room when her breath moved. I held still and watched. | I see the coarse rope against the quiet curve of her shoulders, but the camera misses the held breath settling in the room. I stay behind her, watching the small highlights in her hair. | 0.00 | 0.00 | 0.06 | 0.06 |
| `150525_FL_3679.jpg` | telegram | Her ponytail rests down the center of her back, beside the vertical rope strands. I feel the slight pull of my own shoulders as I follow that line. In the studio, her breath shifts once, then settles. | She kneels with her back to me, ponytail resting down the center beside a long rope strand. I feel the held breath in the room settle into stillness. | 0.00 | 0.00 | 0.07 | 0.00 |
| `150525_FL_3684.jpg` | email | I could see the coarse rope against their smooth, lit skin, but not the small breath that settled their shoulders, or the way the light held them still while the rest of the room fell away. | I kept the camera on her back, but the loose strands above her shoulder held the light beyond the frame’s quiet center. I remember her breathing while I waited for them to settle. | 0.00 | 0.00 | 0.07 | 0.04 |
| `150525_FL_3684.jpg` | telegram | Their shoulders ease on a quiet breath. A thick rope runs from the nape down the spine, joining the dense wraps at the waist. I feel the pull of it in the stillness, while the light rests across their back. | Her shoulders rise a fraction beneath the wraps, then ease. The thick central rope runs from her nape down her spine and disappears into the layered torso ties. I feel the pull of that line in my own back as I watch her breathe. | 0.00 | 0.00 | 0.07 | 0.03 |
| `150525_FL_3685.jpg` | email | I kept the frame tight from mouth to hips, but it could not show the rope’s rough, dry drag beneath my fingers, or the small adjustments I made while the subject held still. The central diamond stayed clear. | I keep thinking about the part beyond the frame: the coarse rope pressing into my hands as I tie it, the faint click of the camera, the small dark mark just below the central knot. | 0.00 | 0.00 | 0.08 | 0.09 |
| `150525_FL_3685.jpg` | telegram | They face me squarely, the frame holding them from mouth to hips. The rope crossings gather into a diamond below the sternum. I notice the cool room at my fingertips while I stand close enough to work. That pressure stays with me. | Her fingers rest beneath the central knot, where a small dark mark breaks the pale skin. I feel the coarse rope press into my palms as I make the photograph. The faint click carries across the cool room. | 0.00 | 0.00 | 0.01 | 0.08 |
| `150525_FL_3689.jpg` | email | I watch your balance stay steady, your hands visible at your sides while your arms draw back. The crop leaves your eyes beyond the frame; I cannot see what your gaze meets or what shifts outside the photograph. | I think the camera missed the breath she held between one moment and the next. Her mouth stays slightly open, her eyes beyond the crop, and the stillness softens at her chest beneath the rope. | 0.00 | 0.00 | 0.01 | 0.04 |
| `150525_FL_3689.jpg` | telegram | Your parted lips catch the light while the crop leaves your eyes and upper face beyond the frame. I feel the rope’s firm pressure across your chest as you stay upright, facing me. The studio stays quiet. | Her mouth stays slightly open while her eyes sit beyond the crop. The rope presses across her chest as she holds the pose close to me. I notice the faint pull of breath at my own throat, then watch her mouth settle without closing. | 0.00 | 0.00 | 0.08 | 0.05 |

## Harness deltas (baseline vs current, lower = less repetitive)

| Platform | Tells rate (baseline) | Tells rate (current) | Tells Δ | Mean cosine (baseline) | Mean cosine (current) | Cosine Δ |
|---|---|---|---|---|---|---|
| email | 0.00 | 0.00 | 0.00 | 0.06 | 0.06 | 0.00 |
| telegram | 0.00 | 0.00 | 0.00 | 0.06 | 0.04 | -0.02 |

## Observed cost per image

A floor, not a bill: `AIService` drops usage-less caption responses before
they reach the counter, and a silent fallback from the single-call SD path to
`generate_multi` is a second paid call that is not counted. The vision call is
counted either way.

| Image | Variant | Calls | Prompt tokens | Completion tokens |
|---|---|---|---|---|
| `150525_FL_.jpg` | baseline | 10 | 15671 | 2117 |
| `150525_FL_.jpg` | current | 10 | 15736 | 2111 |
| `150525_FL_3679.jpg` | baseline | 10 | 15924 | 1828 |
| `150525_FL_3679.jpg` | current | 10 | 16038 | 1956 |
| `150525_FL_3684.jpg` | baseline | 10 | 15997 | 2021 |
| `150525_FL_3684.jpg` | current | 10 | 16221 | 2039 |
| `150525_FL_3685.jpg` | baseline | 10 | 16149 | 1657 |
| `150525_FL_3685.jpg` | current | 10 | 16266 | 1716 |
| `150525_FL_3689.jpg` | baseline | 9 | 14549 | 1814 |
| `150525_FL_3689.jpg` | current | 10 | 16186 | 1894 |
