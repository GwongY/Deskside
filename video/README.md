# Deskside demo video

Entry OC-SS-1022. 1920 × 1080, 60 frames a second, H.264. Made with Remotion and Three.js.

Everyone and every message in it is made up. The app pictures and the two clips were taken from the real Deskside v0.1.1 running on simulated data. Parts that only run on Windows, such as voice and background apps, are drawn, and the picture says "Animated recreation".

## Put in the final voice and render

You need [Node.js](https://nodejs.org) 20 or newer. Python and the AI model are not needed.

1. Open a terminal in the `video` folder and install once:

   ```bash
   npm install
   ```

2. Copy the nine ElevenLabs files into `public/audio/`, over the old ones. The names must be exactly `scene1.mp3` to `scene9.mp3`. The words are in [`VOICEOVER_SCRIPT.md`](VOICEOVER_SCRIPT.md).

3. Render:

   ```bash
   npx remotion render src/index.ts DesksideDemo out/Deskside_OC-SS-1022_Demo.mp4 --codec=h264 --crf=16 --fps=60 --gl=angle
   ```

4. Watch `out/Deskside_OC-SS-1022_Demo.mp4` from start to end with sound.

The timing needs no work. The film measures each file, finds the pauses in it and moves every picture to match.

To look at it before rendering:

```bash
npx remotion studio src/index.ts
```

If the render stops with a graphics error, try `--gl=swangle` in place of `--gl=angle`. It is slower and looks the same. If the PC runs out of memory, add `--concurrency=2`.

## Change something

| To change | Edit |
| --- | --- |
| The words | `src/script.ts`, then `npm run script`. The `{1}` marks are moments the picture waits for. Keep them. |
| A number on screen | `FACT` in `src/theme.ts`, where each has its source |
| A scene | `src/scenes/Scene1.tsx` to `Scene9.tsx` |
| The sounds or music | `tools/make_sound.py`, then run it with Python |

## Take the app pictures again

Only needed if the app changes. Do it on simulated data, never on a real account. The tool stops if "Simulated data" is not on the screen.

1. `tools/seed_demo.py` makes the data.
2. Start the dashboard on that database with `DATA_LABEL=simulated`, and the local AI.
3. `node tools/capture.mjs <name>` takes the pictures. `node tools/film.mjs chat attack` takes the clips.

`npm run review 3` makes a sheet of small pictures of scene 3. `npm run check-timing` checks that the pictures still meet the words.
