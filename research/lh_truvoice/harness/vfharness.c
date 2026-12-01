/* vfharness.c - drive an L&H TTS3000 "C3 11" voice DLL (e.g. Engvm160.dll) directly through its vf* API.
   Ground-truth tool for the lh_truvoice research slice.  Build (x86 only):  build.bat  (cl /O2 vfharness.c)

   Usage: vfharness <voice.dll> <out.wav|-> <phonestring> [spk 1..9] [tuneA 1..9] [tuneB 1..9] [effect -1..7]
                    [a3,a4,a5 fill bytes in hex, default 7e,7e,7e] [maxsamples]
     phonestring : bytes copied verbatim into the a2 (phone) array, index 1..n, exactly like ENGCT160 does.
                   Use \xHH escapes for non-printable bytes (e.g. \x11 sentence boundary).
   Prints the vfP2Tic result (per-phone durations/flags) and the vfGenPcm sample count, writes a 11025 Hz WAV.

   All voice exports are __stdcall and fetched by ORDINAL, exactly as ttsmgr32.dll does (sub_62051440):
     1 vfClose 2 vfGenPcm 3 vfGetCaps 4 vfGetSil 5 vfGetSpkr 6 vfGetVersion 7 vfGetVol 8 vfOpen 9 vfP2Tic
     10 vfSetSegDb 11 vfSetSil 12 vfSetSpkr 13 vfSetSynthRange 14 vfSetVol 15 vfTuneSpkr, 99 TtsEgGetCodeInfo */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { int first, last; unsigned char *a1, *a2, *a3, *a4, *a5; } P2IN;   /* vfP2Tic input  */
typedef struct {                                                                   /* vfP2Tic output */
  void *markers;            /* +0x00 IN: linked list of embedded commands (NULL = none) */
  int unk[4];               /* +0x04..+0x10 untouched by the voice */
  unsigned char *phones;    /* +0x14 -> voice inst+0x505 (a2 after normalisation, index 1 at [0]) */
  unsigned char *a1;        /* +0x18 -> inst+0x5 */
  short *dur;               /* +0x1c -> inst+0x190c (per-phone durations, index i at [i]) */
  int first, last;          /* +0x20, +0x24 */
  int cap;                  /* +0x28 = 0x500 */
  unsigned total;           /* +0x2c = inst->total (value of inst+0xab08: total length in tics, 1 tic = 11 samples) */
  int pad[32];
} P2OUT;

typedef int (__stdcall *F0)(void);
typedef int (__stdcall *F1)(int);
typedef int (__stdcall *F2)(int, int);
typedef int (__stdcall *F3)(int, int, int);
typedef int (__stdcall *FP2T)(int, P2IN *, P2OUT *);
typedef int (__stdcall *FGEN)(int, short *, int, int *);
typedef int (__stdcall *FCAPS)(int, void *);
typedef int (__stdcall *FGSPK)(int, int *, int *, int *);
typedef int (__stdcall *FGI)(int, int *);
typedef void (__stdcall *FCODE)(char *);

static void wav(const char *fn, short *s, int n, int rate) {
  FILE *f; int d = n * 2, r = rate * 2, x; short fmt[2] = {1, 1}, ba[2] = {2, 16};
  if (!strcmp(fn, "-")) return;
  f = fopen(fn, "wb"); if (!f) return;
  fwrite("RIFF", 1, 4, f); x = 36 + d; fwrite(&x, 4, 1, f); fwrite("WAVEfmt ", 1, 8, f);
  x = 16; fwrite(&x, 4, 1, f); fwrite(fmt, 2, 2, f);
  fwrite(&rate, 4, 1, f); fwrite(&r, 4, 1, f); fwrite(ba, 2, 2, f);
  fwrite("data", 1, 4, f); fwrite(&d, 4, 1, f); fwrite(s, 2, n, f); fclose(f);
}

static int unescape(const char *s, unsigned char *o) {
  int n = 0;
  while (*s) {
    if (s[0] == '\\' && s[1] == 'x' && s[2] && s[3]) { char h[3] = {s[2], s[3], 0}; o[n++] = (unsigned char)strtoul(h, 0, 16); s += 4; }
    else o[n++] = (unsigned char)*s++;
  }
  return n;
}

int main(int argc, char **argv) {
  HMODULE h; int vh, r, i, n, total = 0, got, maxs = 11025 * 30;
  static unsigned char a[5][0x600], ph[0x600]; static short pcm[11025 * 61];
  P2OUT out; P2IN in;
  int spk = 1, ta = 5, tb = 5, eff = -1; unsigned fill[3] = {0x7e, 0x7e, 0x7e};
  setvbuf(stdout, NULL, _IONBF, 0);
  if (argc < 4) { fprintf(stderr, "usage: vfharness voice.dll out.wav phonestring [spk ta tb effect fills maxsamples]\n"); return 1; }
  if (argc > 4) spk = atoi(argv[4]);
  if (argc > 5) ta = atoi(argv[5]);
  if (argc > 6) tb = atoi(argv[6]);
  if (argc > 7) eff = atoi(argv[7]);
  if (argc > 8) sscanf(argv[8], "%x,%x,%x", &fill[0], &fill[1], &fill[2]);
  if (argc > 9) maxs = atoi(argv[9]);
  if (maxs > 11025 * 60) maxs = 11025 * 60;
  h = LoadLibraryA(argv[1]);
  if (!h) { fprintf(stderr, "LoadLibrary failed %lu\n", GetLastError()); return 2; }
#define P(o) GetProcAddress(h, (LPCSTR)(o))
  {
    F0 vfOpen = (F0)P(8); F1 vfClose = (F1)P(1); FP2T vfP2Tic = (FP2T)P(9); FGEN vfGenPcm = (FGEN)P(2);
    F2 vfSetSpkr = (F2)P(12); F3 vfTuneSpkr = (F3)P(15); FCAPS vfGetCaps = (FCAPS)P(3); FGSPK vfGetSpkr = (FGSPK)P(5);
    FGI vfGetVol = (FGI)P(7), vfGetSil = (FGI)P(4); FCODE code = (FCODE)P(99);
    WORD fc = 0; char ci[64];
    memset(ci, 0, sizeof ci);
    if (code) { code(ci); printf("TtsEgGetCodeInfo: "); for (i = 0; i < 32; i++) printf("%02x", (unsigned char)ci[i]); printf("\n"); }
    r = vfGetCaps(2, &fc); printf("vfGetCaps(2) r=%d freqcode=%u\n", r, fc);
    vh = vfOpen(); printf("vfOpen -> %d\n", vh); if (vh <= 0) return 3;
    r = vfSetSpkr(vh, spk); printf("vfSetSpkr(%d) -> %d\n", spk, r);
    r = vfTuneSpkr(vh, ta, tb); printf("vfTuneSpkr(%d,%d) -> %d\n", ta, tb, r);
    { int s = 0, x = 0, y = 0, v = 0, sl = 0; vfGetSpkr(vh, &s, &x, &y); vfGetVol(vh, &v); vfGetSil(vh, &sl);
      printf("vfGetSpkr -> spk=%d tuneA=%d tuneB=%d vol=%d sil=%d\n", s, x, y, v, sl); }
    if (eff >= 0) { int hh = vh, v = eff; void *pp[2]; pp[0] = &hh; pp[1] = &v; r = vfGetCaps(98, pp); printf("vfGetCaps(98 effect=%d) -> %d\n", eff, r); }
    { int hh = vh, z = 0; void *pp[2]; pp[0] = &hh; pp[1] = &z; vfGetCaps(99, pp); }
    n = unescape(argv[3], ph);
    for (i = 0; i < n; i++) { a[0][i] = 0; a[1][i] = ph[i]; a[2][i] = (unsigned char)fill[0]; a[3][i] = (unsigned char)fill[1]; a[4][i] = (unsigned char)fill[2]; }
    in.first = 1; in.last = n; in.a1 = a[0]; in.a2 = a[1]; in.a3 = a[2]; in.a4 = a[3]; in.a5 = a[4];
    memset(&out, 0, sizeof out);
    r = vfP2Tic(vh, &in, &out); printf("vfP2Tic -> %d\n", r);
    { int *q = (int *)&out; for (i = 0; i < 12; i++) printf(" out+%02x = %08x\n", i * 4, q[i]); }
    if (r == 0) {
      printf("first=%d last=%d cap=%d total_tics=%u\n", out.first, out.last, out.cap, out.total);
      for (i = out.first; i <= out.last; i++) {
        unsigned char c = out.phones[i - out.first];
        printf("  [%d] ph=%c(%02x) dur=%d\n", i, (c >= 32 && c < 127) ? c : '.', c, out.dur[i]);
      }
      if (argc > 10 && !strcmp(argv[10], "dump")) {
        /* Internal state dump. Offsets are those of the English (unoptimised, Engv?160) build, see lh-truvoice.md. */
        unsigned char *inst = out.phones - 0x505; short *w; int k;
        printf("INST %p\n", inst);
        for (i = out.first; i <= out.last + 1; i++)
          printf("SEG %d id=%d nfr=%d ph=%02x\n", i, *(short *)(inst + 0xa0f0 + 2 * i), *(short *)(inst + 0x9150 + 2 * i), inst[0x504 + i]);
        w = (short *)(inst + 0x9150); printf("NTIM %d\n", w[0]);
        for (k = 1; k <= w[0] + 1 && k < 0xf00; k++) printf("TIM %d end=%d len=%d\n", k, *(short *)(inst + 0x554c + 4 * k), *(short *)(inst + 0x554e + 4 * k));
        for (k = 0; k < 0x280; k++) {
          short *pr = (short *)(inst + 0x464a + 6 * k);
          printf("PIT %d p=%d d=%d x=%d\n", k, pr[0], pr[1], pr[2]);
          if (k > 0 && pr[1] == 0) break;
        }
        printf("SPKPITCHOFS %d\n", *(short *)(inst + 0x554a));
      }
    }
    for (;;) {
      got = 0; r = vfGenPcm(vh, pcm + total, 1024, &got);
      if (r != 0 || got <= 0) break;
      total += got; if (total >= maxs) break;
    }
    printf("vfGenPcm total samples=%d (last r=%d got=%d)\n", total, r, got);
    wav(argv[2], pcm, total, 11025);
    vfClose(vh);
  }
  return 0;
}
