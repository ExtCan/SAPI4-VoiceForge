/* apispy.c - research-only mini debugger: runs a 32-bit program and logs every call to the exports of
   chosen DLLs (args + 64-byte dumps of pointer args, return value + re-dump).  Usage:
     apispy <log.txt> <dll1,dll2,...> <cmdline...>
   Only for reverse engineering (L1); not part of VoiceForge. */
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#define MAXBP 4096
typedef struct { DWORD addr; BYTE orig; char name[96]; int isret; int refs; int active; } BP;
static BP bps[MAXBP]; static int nbp;
static HANDLE hp; static FILE *lg;
static char watch[1024]; static char pfx[256];
static DWORD step_addr[64]; static DWORD step_tid[64]; static int nstep;
typedef struct { DWORD tid, esp, ret; char name[96]; DWORD args[12]; } PEND;
static PEND pend[4096]; static int npend;
static int depth_by_tid[64]; static DWORD tids[64]; static int ntid;
static long calls;
typedef struct { DWORD base, size; char name[64]; } MOD; static MOD mods[512]; static int nmods;
static const char *modof(DWORD a){int i; for(i=0;i<nmods;i++) if(a>=mods[i].base && a<mods[i].base+mods[i].size) return mods[i].name; return "?";}
static int nargs=10, dumplen=96;

static int rd(DWORD a, void *b, DWORD n) { SIZE_T g = 0; return ReadProcessMemory(hp, (void *)(DWORD_PTR)a, b, n, &g) && g == n; }
static int wr(DWORD a, const void *b, DWORD n) { SIZE_T g = 0; DWORD old; VirtualProtectEx(hp, (void *)(DWORD_PTR)a, n, PAGE_EXECUTE_READWRITE, &old);
  int ok = WriteProcessMemory(hp, (void *)(DWORD_PTR)a, b, n, &g); VirtualProtectEx(hp, (void *)(DWORD_PTR)a, n, old, &old); FlushInstructionCache(hp, (void *)(DWORD_PTR)a, n); return ok; }

static BP *find_bp(DWORD a) { int i; for (i = 0; i < nbp; i++) if (bps[i].addr == a) return &bps[i]; return NULL; }
static BP *add_bp(DWORD a, const char *name, int isret) {
  BP *b = find_bp(a); BYTE cc = 0xcc;
  if (b) { if (!isret && !b->isret) { rd(a, &b->orig, 1); if (b->orig != 0xcc) { wr(a, &cc, 1); b->active = 1; } return b; }
    if (isret) { b->refs++; if (!b->active) { rd(a, &b->orig, 1); wr(a, &cc, 1); b->active = 1; } } return b; }
  if (nbp >= MAXBP) return NULL;
  b = &bps[nbp++]; b->addr = a; strncpy(b->name, name, 95); b->isret = isret; b->refs = isret ? 1 : 0;
  if (!rd(a, &b->orig, 1)) { nbp--; return NULL; }
  wr(a, &cc, 1); b->active = 1; return b;
}

static void dump(DWORD p) {
  BYTE buf[512]; int i;
  if (p < 0x10000 || !rd(p, buf, dumplen)) return;
  fprintf(lg, "      *%08lx:", p);
  for (i = 0; i < dumplen; i++) fprintf(lg, "%s%02x", (i % 4) ? "" : " ", buf[i]);
  fprintf(lg, "  |");
  for (i = 0; i < dumplen; i++) fputc(buf[i] >= 32 && buf[i] < 127 ? buf[i] : '.', lg);
  fprintf(lg, "|\n");
}

static void on_load(HANDLE hf, DWORD base) {
  char path[MAX_PATH] = ""; const char *bn; char lw[MAX_PATH]; BYTE hdr[0x400]; DWORD pe, ed, i;
  IMAGE_EXPORT_DIRECTORY ex; DWORD edsz = 0;
  if (hf) GetFinalPathNameByHandleA(hf, path, MAX_PATH, 0);
  bn = strrchr(path, '\\'); bn = bn ? bn + 1 : path;
  strncpy(lw, bn, MAX_PATH - 1); lw[MAX_PATH - 1] = 0; _strlwr(lw);
  fprintf(lg, "LOAD %08lx %s\n", base, path); fflush(lg);
  {
    char w[1024]; char *tok; int hit = 0;
    strcpy(w, watch); _strlwr(w);
    pfx[0] = 0;
    for (tok = strtok(w, ","); tok; tok = strtok(NULL, ",")) { char *c = strchr(tok, ':'); if (c) *c++ = 0; if (!strcmp(tok, lw)) { hit = 1; strcpy(pfx, c ? c : ""); } }
    if (!hit) return;
  }
  if (!rd(base, hdr, sizeof hdr)) return;
  pe = *(DWORD *)(hdr + 0x3c);
  ed = *(DWORD *)(hdr + pe + 0x78); { DWORD esz = *(DWORD *)(hdr + pe + 0x7c); edsz = esz; }
  if (!ed || !rd(base + ed, &ex, sizeof ex)) return;
  {
    DWORD *funcs = calloc(ex.NumberOfFunctions, 4), *names = calloc(ex.NumberOfNames + 1, 4); WORD *ords = calloc(ex.NumberOfNames + 1, 2);
    rd(base + ex.AddressOfFunctions, funcs, ex.NumberOfFunctions * 4);
    rd(base + ex.AddressOfNames, names, ex.NumberOfNames * 4);
    rd(base + ex.AddressOfNameOrdinals, ords, ex.NumberOfNames * 2);
    for (i = 0; i < ex.NumberOfFunctions; i++) {
      char nm[96]; DWORD j; _snprintf(nm, 95, "%s!ord%lu", bn, i + ex.Base); nm[95] = 0;
      for (j = 0; j < ex.NumberOfNames; j++) if (ords[j] == i) { char s[64] = ""; rd(base + names[j], s, 63); s[63] = 0; _snprintf(nm, 95, "%s!%s", bn, s); }
      { const char *x = strchr(nm, '!'); x = x ? x + 1 : nm;
        if (funcs[i] && !(funcs[i] >= ed && funcs[i] < ed + edsz) && (!pfx[0] || !_strnicmp(x, pfx, strlen(pfx)))) add_bp(base + funcs[i], nm, 0); }
    }
    fprintf(lg, "  trapped %lu exports\n", ex.NumberOfFunctions);
  }
}

int main(int argc, char **argv) {
  STARTUPINFOA si; PROCESS_INFORMATION pi; DEBUG_EVENT de; char cmd[8192] = ""; int i;
  if (argc < 4) { fprintf(stderr, "apispy log dlls cmd...\n"); return 1; }
  lg = fopen(argv[1], "w"); strcpy(watch, argv[2]);
  if (getenv("SPY_NARGS")) nargs = atoi(getenv("SPY_NARGS")); if (getenv("SPY_DUMP")) dumplen = atoi(getenv("SPY_DUMP")); if (dumplen > 512) dumplen = 512;
  for (i = 3; i < argc; i++) { strcat(cmd, "\""); strcat(cmd, argv[i]); strcat(cmd, "\" "); }
  memset(&si, 0, sizeof si); si.cb = sizeof si;
  if (!CreateProcessA(NULL, cmd, NULL, NULL, FALSE, DEBUG_ONLY_THIS_PROCESS, NULL, NULL, &si, &pi)) { fprintf(stderr, "CreateProcess %lu\n", GetLastError()); return 1; }
  hp = pi.hProcess;
  for (;;) {
    DWORD cont = DBG_CONTINUE;
    if (!WaitForDebugEvent(&de, INFINITE)) break;
    if (de.dwDebugEventCode == LOAD_DLL_DEBUG_EVENT) { on_load(de.u.LoadDll.hFile, (DWORD)(DWORD_PTR)de.u.LoadDll.lpBaseOfDll); if (de.u.LoadDll.hFile) CloseHandle(de.u.LoadDll.hFile); }
    else if (de.dwDebugEventCode == CREATE_PROCESS_DEBUG_EVENT) { if (de.u.CreateProcessInfo.hFile) CloseHandle(de.u.CreateProcessInfo.hFile); }
    else if (de.dwDebugEventCode == EXIT_PROCESS_DEBUG_EVENT) { fprintf(lg, "EXIT %lu calls=%ld\n", de.u.ExitProcess.dwExitCode, calls); break; }
    else if (de.dwDebugEventCode == EXCEPTION_DEBUG_EVENT) {
      EXCEPTION_RECORD *er = &de.u.Exception.ExceptionRecord; DWORD a = (DWORD)(DWORD_PTR)er->ExceptionAddress;
      HANDLE th = OpenThread(THREAD_ALL_ACCESS, FALSE, de.dwThreadId); CONTEXT c; c.ContextFlags = CONTEXT_FULL;
      GetThreadContext(th, &c);
      if (er->ExceptionCode == EXCEPTION_BREAKPOINT && find_bp(a)) {
        BP *b = find_bp(a); int k;
        wr(a, &b->orig, 1); b->active = 0;
        c.Eip = a;
        if (!b->isret) {
          DWORD st[13]; rd(c.Esp, st, sizeof st); calls++;
          fprintf(lg, "[%lu] CALL %s(", de.dwThreadId, b->name);
          for (k = 1; k <= nargs; k++) fprintf(lg, "%s%lx", k > 1 ? "," : "", st[k]);
          fprintf(lg, ") ret=%08lx from %s\n", st[0], modof(st[0]));
          for (k = 1; k <= nargs; k++) dump(st[k]);
          if (npend < 4096) { PEND *p = &pend[npend++]; p->tid = de.dwThreadId; p->esp = c.Esp; p->ret = st[0]; strcpy(p->name, b->name); memcpy(p->args, st + 1, 48); }
          add_bp(st[0], "ret", 1);
          /* re-arm after single step */
          step_addr[nstep] = a; step_tid[nstep++] = de.dwThreadId; c.EFlags |= 0x100;
        } else {
          /* return: match pending (same tid, esp == p->esp + 4 .. ) */
          int m;
          for (m = npend - 1; m >= 0; m--) if (pend[m].tid == de.dwThreadId && pend[m].ret == a && c.Esp > pend[m].esp) break;
          if (m >= 0) {
            fprintf(lg, "[%lu] RET  %s = %lx\n", de.dwThreadId, pend[m].name, c.Eax);
            for (k = 0; k < nargs; k++) dump(pend[m].args[k]);
            pend[m] = pend[--npend];
          }
          b->refs--;
          if (b->refs > 0) { step_addr[nstep] = a; step_tid[nstep++] = de.dwThreadId; c.EFlags |= 0x100; }
        }
        SetThreadContext(th, &c);
      } else if (er->ExceptionCode == EXCEPTION_SINGLE_STEP) {
        int k; BYTE cc = 0xcc;
        for (k = 0; k < nstep; k++) if (step_tid[k] == de.dwThreadId) {
          BP *b = find_bp(step_addr[k]); if (b && !b->active) { rd(b->addr, &b->orig, 1); wr(b->addr, &cc, 1); b->active = 1; }
          step_addr[k] = step_addr[--nstep]; step_tid[k] = step_tid[nstep]; k--;
        }
      } else if (er->ExceptionCode == EXCEPTION_BREAKPOINT) {
        /* system breakpoint */
      } else cont = DBG_EXCEPTION_NOT_HANDLED;
      CloseHandle(th);
    }
    fflush(lg);
    ContinueDebugEvent(de.dwProcessId, de.dwThreadId, cont);
  }
  fclose(lg);
  return 0;
}
