# Extreme values mode

Normally every slider and field stops at a range where the voice still sounds like speech. **View > Extreme values (past the normal limits)** widens them to the hard limits of the original engines: a pitch twenty times higher, formants three times smaller, a voice slowed down four times, a blown loudspeaker. It is for experiments, special effects and characters that are meant to sound broken.

While the mode is on, a red **EXTREME** badge shows in the status bar (click it to open this topic) and on the Home page, and the setting is remembered for the next start. Turn it off the same way; values outside the normal range are then pulled back to it.

## What changes

- **Sliders widen.** Every slider that knows an extreme range (the Designer, Character Voices, the effect pages) reaches the engine's hard limits. Spin boxes such as *Base pitch* (Designer, Identity: 10 to 4000 Hz instead of 30 to 1000), *Age* (Identity: up to 65535) and the variant pitch factor follow.
- **Red badges.** A control whose value is outside the recommended range shows a red badge in place of its unit. Hover over the badge for the reason.
- **More presets.** The Designer lists five extra presets while the mode is on: *abyss*, *helium*, *mosquito*, *slow-motion* and *blown-speaker*. Each one was rendered with the original engine.
- **Saved work remembers it.** A design saved with extreme values records that it needs the mode. Loading it with the mode off asks whether to turn it on; otherwise its values are clipped to the normal ranges.
- **The checks follow.** Every check in VoiceForge (designs, variants, characters, effects) uses the wider limits while the mode is on.

## The three badges

| Badge | Meaning |
|---|---|
| **EXTREME** | Past the normal limit (or outside the recommended range while the mode is on). The voice still loads in the original engine, but may clip, buzz or not sound like speech. |
| **UNSTABLE** | The engine reads past one of its tables for this value: two renders of the same text can differ. Allowed, with this warning. Example: a Microsoft pitch factor of 0.3 or less. |
| **CRASH** | Known to crash the original engine, at least for some texts. Examples: TruVoice base speed 45 or below, TruVoice F3 far above normal, a Microsoft reverb preset outside 1 to 7. |

## Values that crash the engine

Values with a **CRASH** badge are allowed for **previews and WAV export** only. Previews run the engine in a separate process, so a crash ends only that render: VoiceForge shows *the engine crashed for this text* and keeps running.

Installing such a voice is different: inside MS Agent a crash closes the whole program that is speaking. When an install plan contains crash values, **Build & Install** and **Character Voices** ask twice (*1 of 2*, *2 of 2*) before they write the install script. Answer No to either question and nothing is written. The uninstall script undoes such an install as usual.

The crash limits were measured with many sentences, but where exactly an engine crashes can depend on the text, so values just below a crash band can still crash on a sentence nobody tried. Test the lines your character will really say.

## Recommended use

1. Turn the mode on, push the sliders, listen to previews and export the WAVs you like.
2. For a voice that MS Agent will use, keep the values without CRASH badges, or test every line it will speak.
3. Turn the mode off again for everyday work: the normal limits keep voices sounding like speech.

## On the command line

`--extreme` switches the mode on for one command (it does not change the desktop program's setting), and `voiceforge limits` lists every range:

```
voiceforge limits truvoice
voiceforge --extreme design sam --pitch 8 --formant-shift 2.5 -o mosquito.vce --preview
voiceforge --extreme presets
voiceforge install mosquito.vce --confirm-crash 2
```

`--confirm-crash 2` is the command line's double confirmation for installing values that crash the engine (`voiceforge lh install` takes it too).
