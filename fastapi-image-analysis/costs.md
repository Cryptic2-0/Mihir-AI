# Cost of the last ingest run

Written by `scripts/ingest_from_db.py`, in full, at the end of every run. It describes **the last run only** -- the running history is `./image_data/scenes.csv` and `./image_data/urls.csv`.

## The run

| | |
|---|---|
| Started | 2026-08-06 12:17:45 UTC |
| Finished | 2026-08-06 12:18:44 UTC |
| Wall clock | 47.8 s |
| Source | shyamhpz_shyamsteel.dealerhistory.selfieimage_s3 (newest 20 by entry_timestamp) |
| Images requested | 20 |
| Images processed | 20 |
| Succeeded | 20 |
| Failed | 0 |
| Vision model | `gemini-2.5-flash` |
| Embedding model | `gemini-embedding-2` |
| Index reset first | yes -- vectors removed: images 54, scenes 49 |
| Spend ceiling | $0.5000 (not reached) |

## What it cost

**$0.0566** for 20 image(s), 73,551 tokens.

| Stage | Tokens | USD / 1M | Cost | Share | Basis |
|---|---:|---:|---:|---:|---|
| Vision input (`generateContent`) | 50,463 | $0.30 | $0.0151 | 26.8% | measured |
| Vision output (`generateContent`) | 15,139 | $2.50 | $0.0378 | 66.9% | measured |
| Image embed (`embedContent`) | 5,160 | $0.45 | $0.002322 | 4.1% | counted |
| Scene embed (`embedContent`) | 2,789 | $0.45 | $0.001255 | 2.2% | counted |
| **Total** | **73,551** | | **$0.0566** | | mixed |

*Measured* means Google reported the number in `usageMetadata`. *Counted* means this service worked it out: `embedContent` returns a vector and no usage at all, so an image is charged at a flat 258 tokens (measured once with `countTokens`, and flat because the image is resized onto a fixed grid) and the scene answer at one token per four characters. The two embedding lines are therefore the only estimates in the file, and together they are a small share of the total.

## Per image

| # | Image | Status | Vision in | Vision out | Thought | Img embed | Scene embed | Tokens | Cost | Sec |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | `img-19750bb1e44a0b14c8819e0a6323e799` | success | 2,403 | 541 | 0 | 258 | 147 | 3,349 | $0.002256 | 12.6 |
| 2 | `img-1ca2915c168d29894e24f53effa19660` | success | 2,403 | 548 | 0 | 258 | 157 | 3,366 | $0.002278 | 12.3 |
| 3 | `img-df53d1a8d8b72d2d44c115502780a16b` | success | 2,403 | 680 | 0 | 258 | 153 | 3,494 | $0.002606 | 12.5 |
| 4 | `img-9cd0cb12a2771f2d1cd3a33b290ff53e` | success | 2,403 | 536 | 0 | 258 | 154 | 3,351 | $0.002246 | 11.9 |
| 5 | `img-866e063388cd5d5ea2bd10c2a8e0f6ba` | success | 2,403 | 648 | 0 | 258 | 140 | 3,449 | $0.002520 | 12.9 |
| 6 | `img-3c14c0affeb78a646734e016080dac77` | success | 2,403 | 566 | 0 | 258 | 176 | 3,403 | $0.002331 | 10.9 |
| 7 | `img-f05c39d86fb7aa83559f5388161ccebd` | success | 2,403 | 648 | 0 | 258 | 153 | 3,462 | $0.002526 | 11.7 |
| 8 | `img-15b4d8076c31425a7dc7b4fd8fb18026` | success | 2,403 | 549 | 0 | 258 | 153 | 3,363 | $0.002278 | 11.2 |
| 9 | `img-734b755f635ac0fddf064c8351a392f6` | success | 2,403 | 541 | 0 | 258 | 157 | 3,359 | $0.002260 | 10.3 |
| 10 | `img-10ab3806be224d5a77173700547718c3` | success | 2,403 | 533 | 0 | 258 | 129 | 3,323 | $0.002228 | 10.4 |
| 11 | `img-1eb20001c7fbd682750799b8cc9ebbe5` | success | 2,403 | 612 | 0 | 258 | 96 | 3,369 | $0.002410 | 9.9 |
| 12 | `img-6698e77e7bcbb4598ad0388b4d22319d` | success | 4,806 | 3,978 | 0 | 258 | 56 | 9,098 | $0.0115 | 24.1 |
| 13 | `img-5ccec1e700ae3d86fcaeba44dfa892d6` | success | 2,403 | 656 | 0 | 258 | 154 | 3,471 | $0.002546 | 11.5 |
| 14 | `img-5f11550662d32d4f756a7caeedda06be` | success | 2,403 | 511 | 0 | 258 | 105 | 3,277 | $0.002162 | 8.7 |
| 15 | `img-be67329dd63f4edf1ff7eaccaea9b53f` | success | 2,403 | 592 | 0 | 258 | 185 | 3,438 | $0.002400 | 8.6 |
| 16 | `img-1f09f834973304874fbe3b66ae69130a` | success | 2,403 | 636 | 0 | 258 | 125 | 3,422 | $0.002483 | 9.3 |
| 17 | `img-27f40d89c379141ca33b9f9cd53bb0db` | success | 2,403 | 683 | 0 | 258 | 171 | 3,515 | $0.002621 | 10.3 |
| 18 | `img-83204a3aa128e3ab6baf6c2683e3146a` | success | 2,403 | 637 | 0 | 258 | 125 | 3,423 | $0.002486 | 9.7 |
| 19 | `img-07c43ee2eb82598f00c24317707aca05` | success | 2,403 | 517 | 0 | 258 | 122 | 3,300 | $0.002184 | 7.5 |
| 20 | `img-02bc6e5307d98121ee021575a7181de5` | success | 2,403 | 527 | 0 | 258 | 131 | 3,319 | $0.002213 | 6.1 |

## At corpus scale

Averaged over the 20 image(s) that succeeded: **$0.002828 and 3,678 tokens each**. Failures are excluded from the average and included in the total above, because a failure rate is not constant across a corpus and projecting one is guesswork.

| Corpus | Images | Projected cost |
|---|---:|---:|
| 1,000 images | 1,000 | $2.8282 |
| the July 2026 slice | 54,622 | $154.4804 |
| every row with a link | 2,552,790 | $7,219.7305 |

A straight multiplication, and it assumes a corpus that photographs like this sample. Two things move it in opposite directions. Upward: an image whose answer truncates is asked again, and both calls are billed -- that image lands in this average at roughly five times the going rate, so a sample that happened to contain none of them projects low. Downward: nothing here is retried at the *batch* rate, which is half. What is excluded either way is the spend of images that failed outright, which is in the run total above but not in this average.

## Rates used

| Setting | USD per 1M tokens |
|---|---:|
| `PRICE_VISION_INPUT_PER_M` | $0.30 |
| `PRICE_VISION_OUTPUT_PER_M` | $2.50 |
| `PRICE_EMBED_PER_M` | $0.45 |

List rates, not an invoice. Nothing here reads Google's billing API, so this file is what the run *should* have cost at the configured rates -- check it against the console before quoting it.
