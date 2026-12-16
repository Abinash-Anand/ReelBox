# Post kit and verdicts (Phase 15)

## Goal
Next to each final Reel: a cover image and the post text with hashtags, so posting is
upload, paste, add the song. And a way to record the user's verdict against their own edit.

## Post kit (stage `post`, after `render`; skipped for previews)
- Cover: candidate moments at the middle of each shot, spread over the Reel (the title
  card's hold first when there is a title), at most `post.cover_candidates`. The title
  frame comes from the Reel; a shot's frame comes from its clip with the Reel's crop
  (`geometry.crop_at`, punch-ins included) and grade, without captions, because a talk has
  captions on screen almost all the time and half a sentence on a cover looks unfinished. GWDG's vision
  model picks the best cover (cached `llm/cover.json`); without it, the frame from the clip
  with the best look (shots.json), else the first piece. Saved as `<reel>_cover.jpg`
  (full size).
- Text: the story model writes `{"caption": ..., "hashtags": [...]}` in the Reel's language
  from the kept sentences, clip descriptions, title and brief; told to use only what is said
  or seen. Hashtags are checked (`#` + letters/digits/underscore, at most
  `post.max_hashtags`, no repeats). Cached `llm/post.json`. Without a key: the title or the
  first sentence, no hashtags, one warning. Saved as `<reel>_post.txt`.
- `post.json` (contract `PostKit`): caption, hashtags, cover time and the two file paths.

## Verdicts
`reelbox verdict <job-id> reelbox|mine|tie [--note "..."]`: appended to
`jobs/<id>/evals/verdicts.json` (contract `Verdict`: when, winner, note, style digest).
`reelbox eval` prints the job's latest verdict; `eval --set` counts wins per split. Notes are
read when tuning and turned into checks by hand: they are the user's words, not rules.
