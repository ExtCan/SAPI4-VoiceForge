"""Tests for voiceforge.sing.midi: the Standard MIDI File reader and writer.

Every file is generated here: hand-assembled SMF bytes (running status, note-on velocity 0,
tempo changes, lyrics, SMPTE division, RMID wrapper, damaged files) and writer round trips.
Run: ``py -X utf8 -m unittest tests.test_sing_midi -v``
"""
import os
import struct
import tempfile
import unittest

from voiceforge.errors import FormatError
from voiceforge.sing import melodies
from voiceforge.sing.melody import Melody, Note, parse_notation
from voiceforge.sing.midi import melody_to_midi, midi_info, parse_midi, read_smf, write_midi


def vlq(v):
    out = [v & 0x7F]
    v >>= 7
    while v:
        out.append(0x80 | (v & 0x7F))
        v >>= 7
    return bytes(reversed(out))


def track(*events, eot=True):
    """events: (delta, raw bytes)."""
    body = b''.join(vlq(d) + raw for d, raw in events)
    if eot:
        body += b'\x00\xFF\x2F\x00'
    return b'MTrk' + struct.pack('>I', len(body)) + body


def header(fmt, ntrk, division):
    return b'MThd' + struct.pack('>IHHH', 6, fmt, ntrk, division)


def tempo(bpm):
    us = int(round(60e6 / bpm))
    return b'\xFF\x51\x03' + us.to_bytes(3, 'big')


def meta(t, payload):
    return b'\xFF' + bytes([t]) + vlq(len(payload)) + payload


class ReadHandMade(unittest.TestCase):
    def test_type0_running_status_and_vel0(self):
        ppq = 96
        trk = track((0, tempo(100)), (0, meta(0x58, bytes([3, 2, 24, 8]))), (0, meta(0x59, bytes([1, 0]))),
                    (0, meta(0x03, b'Tune')),
                    (0, b'\x90\x3C\x64'),            # C4 on
                    (96, b'\x3C\x00'),               # running status, velocity 0 = off
                    (0, b'\x3E\x50'),                # D4 on (running status)
                    (48, b'\x80\x3E\x40'),           # D4 off
                    (48, b'\x90\x40\x7F'),           # E4 on after a 48-tick rest
                    (192, b'\x40\x00'))
        m = parse_midi(header(0, 1, ppq) + trk)
        self.assertEqual([n.pitch for n in m.notes], [60, 62, 64])
        self.assertEqual([n.start for n in m.notes], [0.0, 1.0, 2.0])
        self.assertEqual([n.length for n in m.notes], [1.0, 0.5, 2.0])
        self.assertEqual([n.velocity for n in m.notes], [100, 80, 127])
        self.assertAlmostEqual(m.tempo, 100.0, places=3)
        self.assertEqual(m.time_signature, (3, 4))
        self.assertEqual(m.key, 'G')
        self.assertEqual(m.title, 'Tune')

    def test_type1_tempo_map_lyrics_drums_track_choice(self):
        ppq = 480
        conductor = track((0, tempo(120)), (1920, tempo(60)))
        melody = track((0, meta(0x03, b'Voice')), (0, meta(0x05, b'Hel')), (0, b'\x91\x43\x64'),
                       (480, b'\x81\x43\x00'), (0, meta(0x05, b'lo')), (0, b'\x91\x45\x64'),
                       (1440, b'\x81\x45\x00'), (0, b'\x91\x47\x64'), (480, b'\x81\x47\x00'))
        drums = track(*[(0 if i == 0 else 240, b'\x99\x24\x64') for i in range(6)] +
                      [(10, b'\x89\x24\x00')])
        bass = track((0, b'\x92\x24\x64'), (1920, b'\x82\x24\x00'))
        data = header(1, 4, ppq) + conductor + melody + drums + bass
        info = midi_info(data)
        self.assertEqual(info['format'], 1)
        self.assertEqual([t['n_notes'] for t in info['tracks']], [0, 3, 6, 1])
        self.assertEqual(info['tracks'][2]['n_melodic'], 0)
        self.assertTrue(info['tracks'][1]['has_lyrics'])
        self.assertEqual(info['tracks'][1]['channels'], [1])
        m = parse_midi(data)                                  # auto: track 1 (drums skipped)
        self.assertEqual([n.pitch for n in m.notes], [67, 69, 71])
        self.assertEqual([n.syllable for n in m.notes], ['Hel', 'lo', None])
        self.assertEqual(m.title, 'Voice')
        self.assertEqual(m.tempo_map, [(0.0, 120.0), (4.0, 60.0)])
        self.assertAlmostEqual(m.beat_to_seconds(m.notes[2].start), 2.0 + 0.0)   # beat 4 at 2 s
        self.assertAlmostEqual(m.duration_seconds, 3.0)
        b = parse_midi(data, track=3)
        self.assertEqual([n.pitch for n in b.notes], [36])
        d = parse_midi(data, track=2, include_drums=True)
        self.assertEqual(len(d.notes), 6)
        with self.assertRaises(FormatError):
            parse_midi(data, track=9)
        with self.assertRaises(FormatError):
            parse_midi(data, track=1, channel=5)

    def test_chords_top_bottom_all(self):
        trk = track((0, b'\x90\x3C\x64'), (0, b'\x90\x40\x64'), (0, b'\x90\x43\x64'),
                    (480, b'\x80\x3C\x00'), (0, b'\x80\x40\x00'), (0, b'\x80\x43\x00'),
                    (0, b'\x90\x3E\x64'), (0, b'\x90\x41\x64'), (480, b'\x80\x3E\x00'), (0, b'\x80\x41\x00'))
        data = header(0, 1, 480) + trk
        self.assertEqual([n.pitch for n in parse_midi(data).notes], [67, 65])
        self.assertEqual([n.pitch for n in parse_midi(data, mono='bottom').notes], [60, 62])
        allm = parse_midi(data, mono='all')
        self.assertEqual(len(allm.notes), 5)
        self.assertFalse(allm.is_monophonic())

    def test_overlap_cut_and_open_notes(self):
        trk = track((0, b'\x90\x3C\x64'), (240, b'\x90\x3E\x64'), (480, b'\x80\x3C\x00'),
                    (0, b'\x80\x3E\x00'), (0, b'\x90\x40\x64'), (100, b'\xFF\x01\x00'))   # E4 never ends
        m = parse_midi(header(0, 1, 480) + trk)
        self.assertEqual([n.pitch for n in m.notes], [60, 62, 64])
        self.assertAlmostEqual(m.notes[0].length, 0.5)        # cut where D4 starts
        self.assertGreater(m.notes[2].length, 0)               # closed at the end of the track

    def test_smpte_and_sysex_and_unknown_chunk(self):
        div = ((256 - 25) << 8) | 40                           # 25 fps x 40 ticks = 1000 ticks/s
        trk = track((0, b'\xF0\x05\x7E\x7F\x09\x01\xF7'), (0, b'\xC0\x34'), (0, b'\xB0\x07\x64'),
                    (0, b'\x90\x45\x64'), (500, b'\x80\x45\x00'), (250, b'\xE0\x00\x40'),
                    (0, b'\x90\x47\x64'), (1000, b'\x80\x47\x00'))
        alien = b'XFIH' + struct.pack('>I', 4) + b'abcd'
        m = parse_midi(header(0, 1, div) + alien + trk)
        self.assertEqual([n.pitch for n in m.notes], [69, 71])
        self.assertAlmostEqual(m.beat_to_seconds(m.notes[1].start), 0.75)
        self.assertAlmostEqual(m.beat_to_seconds(m.notes[1].end), 1.75)

    def test_rmid_wrapper(self):
        smf = header(0, 1, 96) + track((0, b'\x90\x3C\x64'), (96, b'\x80\x3C\x00'))
        riff = b'RIFF' + struct.pack('<I', 4 + 8 + len(smf)) + b'RMID' + b'data' + struct.pack('<I', len(smf)) + smf
        self.assertEqual([n.pitch for n in parse_midi(riff).notes], [60])

    def test_kar_text_lyrics(self):
        trk = track((0, meta(0x01, b'@KMIDI KARAOKE FILE')), (0, meta(0x01, b'/Sing')), (0, b'\x90\x3C\x64'),
                    (96, b'\x80\x3C\x00'), (0, meta(0x01, b'ing')), (0, b'\x90\x3E\x64'), (96, b'\x80\x3E\x00'))
        m = parse_midi(header(0, 1, 96) + trk)
        self.assertEqual([n.syllable for n in m.notes], ['Sing', 'ing'])
        self.assertEqual([n.syllable for n in parse_midi(header(0, 1, 96) + trk, lyrics=False).notes], [None, None])

    def test_damaged_files(self):
        good = header(0, 1, 96) + track((0, b'\x90\x3C\x64'), (96, b'\x80\x3C\x00'))
        cases = {
            'no header': b'RIFFxxxx' + good,
            'bad format': header(3, 1, 96) + good[14:],
            'zero division': header(0, 1, 0) + good[14:],
            'data without status': header(0, 1, 96) + track((0, b'\x3C\x64')),
            'long vlq': header(0, 1, 96) + b'MTrk' + struct.pack('>I', 9) + b'\x81\x81\x81\x81\x01\x90\x3C\x64\x00',
            'truncated meta': header(0, 1, 96) + b'MTrk' + struct.pack('>I', 4) + b'\x00\xFF\x03\x10',
            'system message': header(0, 1, 96) + track((0, b'\xF8')),
            'no notes': header(0, 1, 96) + track((0, tempo(120))),
            'empty': b'',
        }
        for name, data in cases.items():
            with self.assertRaises(FormatError, msg=name):
                parse_midi(data)
        # a track whose chunk length runs past the file end is read as far as it goes
        cut = good[:-4]
        self.assertEqual([n.pitch for n in parse_midi(cut).notes], [60])

    def test_bad_arguments(self):
        data = header(0, 1, 96) + track((0, b'\x90\x3C\x64'), (96, b'\x80\x3C\x00'))
        with self.assertRaises(ValueError):
            parse_midi(data, mono='loudest')
        with self.assertRaises(ValueError):
            parse_midi(data, channel=16)


class WriteRoundTrip(unittest.TestCase):
    def key(self, m):
        return [(n.pitch, round(n.start, 4), round(n.length, 4), n.syllable) for n in m.notes]

    def test_library_roundtrip_both_formats(self):
        for name in melodies.names():
            m = melodies.get(name)
            for fmt in (0, 1):
                for rs in (True, False):
                    back = parse_midi(melody_to_midi(m, fmt=fmt, running_status=rs))
                    self.assertEqual(self.key(back), self.key(m), '%s fmt %d' % (name, fmt))
                    self.assertAlmostEqual(back.tempo, m.tempo, places=2)
                    self.assertEqual(back.time_signature, m.time_signature)

    def test_tempo_map_lyrics_key(self):
        m = parse_notation('T=90 K=Ebm M=6/8 Eb4/8:Hap Eb4/16:py F4/4.:birth')
        m.tempo_map = [(0.0, 90.0), (1.0, 45.0)]
        m.title = 'Test'
        back = parse_midi(melody_to_midi(m, ppq=960))
        self.assertEqual(self.key(back), self.key(m))
        self.assertEqual(back.key, 'Ebm')
        self.assertEqual(back.time_signature, (6, 8))
        self.assertEqual([(round(b, 4), round(t, 3)) for b, t in back.tempo_map], [(0.0, 90.0), (1.0, 45.0)])
        self.assertEqual(back.title, 'Test')
        self.assertAlmostEqual(back.duration_seconds, m.duration_seconds, places=4)
        smf = read_smf(melody_to_midi(m))
        self.assertEqual((smf.format, len(smf.tracks), smf.division), (1, 2, 480))

    def test_write_file_and_invalid(self):
        m = melodies.get('scale')
        with tempfile.TemporaryDirectory() as d:
            p = write_midi(m, os.path.join(d, 'scale.mid'), fmt=0)
            self.assertEqual(self.key(parse_midi(p)), self.key(m))
        with self.assertRaises(FormatError):
            melody_to_midi(Melody([Note(60, 0, 0)]))
        with self.assertRaises(ValueError):
            melody_to_midi(m, fmt=2)

    def test_long_delta_vlq(self):
        m = Melody([Note(60, 0, 1), Note(62, 5000, 1)])      # deltas need 3-byte VLQs
        self.assertEqual(self.key(parse_midi(melody_to_midi(m))), self.key(m))


if __name__ == '__main__':
    unittest.main()
