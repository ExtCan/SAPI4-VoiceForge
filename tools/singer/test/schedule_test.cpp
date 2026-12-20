// schedule_test.exe OPS OUT - runs a list of schedule operations through the plugin's Schedule (schedule.cpp)
// and writes every read, so tests/test_singer_plugin.py can compare it with voiceforge/singer/schedule.py.
//
// OPS is a binary file of operations (little-endian):
//   'A' t0:i64 fade:i64 n:i64 now:i64 use_now:u8 pcm:f32[n]    apply an edit
//   'R' t:i64 n:i64                                            read n samples (appended to OUT as f32)
//   'F' before:i64                                             forget
//   'C' t:i64                                                  clear
// Exit status 0, or 2 for a bad file. Edits released by the schedule are counted and freed; at the end
// the program checks that every edit was either released or is still played (no leak, no double free).
#include "../schedule.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <set>
#include <vector>

using namespace vfs;

struct CountTrash : Trash {
    std::set<Edit *> live;
    int released = 0;
    int bad = 0;
    void release(Edit *e) override {
        if (!live.count(e)) {
            bad++;
            return;
        }
        live.erase(e);
        released++;
        Edit::destroy(e);
    }
};

template <typename T>
static bool get(FILE *f, T &v) {
    return fread(&v, sizeof(T), 1, f) == 1;
}

int main(int argc, char **argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: schedule_test OPS OUT\n");
        return 2;
    }
    FILE *in = fopen(argv[1], "rb");
    FILE *out = fopen(argv[2], "wb");
    if (!in || !out) {
        fprintf(stderr, "cannot open the files\n");
        return 2;
    }
    Schedule s;
    CountTrash trash;
    std::vector<float> buf;
    int ops = 0, refused = 0;
    for (;;) {
        unsigned char op;
        if (!get(in, op)) break;
        ops++;
        if (op == 'A') {
            int64_t t0, fade, n, now;
            unsigned char useNow;
            if (!get(in, t0) || !get(in, fade) || !get(in, n) || !get(in, now) || !get(in, useNow)) return 2;
            Edit *e = Edit::create(t0, fade, n);
            if (!e) return 2;
            if (n && fread(e->pcm, sizeof(float), (size_t)n, in) != (size_t)n) return 2;
            trash.live.insert(e);
            if (!s.apply(e, now, useNow != 0, trash)) refused++;
        } else if (op == 'R') {
            int64_t t, n;
            if (!get(in, t) || !get(in, n) || n < 0) return 2;
            buf.assign((size_t)n, 0.0f);
            s.read(t, n, buf.data());
            if (n) fwrite(buf.data(), sizeof(float), (size_t)n, out);
        } else if (op == 'F') {
            int64_t before;
            if (!get(in, before)) return 2;
            s.forget(before, trash);
        } else if (op == 'C') {
            int64_t t;
            if (!get(in, t)) return 2;
            s.clear(t, trash);
        } else {
            fprintf(stderr, "bad op %d\n", op);
            return 2;
        }
    }
    fclose(in);
    fclose(out);
    // what is still alive must be exactly what the remaining segments play
    s.clear(INT64_MIN, trash);
    printf("{\"ops\": %d, \"released\": %d, \"left\": %zu, \"bad_release\": %d, \"refused\": %d}\n", ops,
           trash.released, trash.live.size(), trash.bad, refused);
    return (trash.bad || !trash.live.empty()) ? 1 : 0;
}
