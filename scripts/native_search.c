/* Read-only compiled search helper for the CERN Open Data catalogue.
 * Exposes SQLite FTS5 search + exact lookup through a small C ABI callable via ctypes.
 */
#include <sqlite3.h>
#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { sqlite3 *db; } SearchHandle;

static int is_token_char(unsigned char c) {
    return isalnum(c) || c == '_' || c == '.' || c == ':' || c == '/' || c == '-';
}

static void lower_copy(char *dst, const char *src, size_t cap) {
    size_t i = 0;
    for (; src[i] && i + 1 < cap; i++) dst[i] = (char)tolower((unsigned char)src[i]);
    dst[i] = 0;
}

void *search_open(const char *path) {
    sqlite3 *db = NULL;
    if (sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, NULL) != SQLITE_OK) {
        if (db) sqlite3_close(db);
        return NULL;
    }
    sqlite3_exec(db, "PRAGMA mmap_size=1073741824; PRAGMA cache_size=-65536; PRAGMA query_only=ON;", NULL, NULL, NULL);
    SearchHandle *h = (SearchHandle *)malloc(sizeof(SearchHandle));
    if (!h) { sqlite3_close(db); return NULL; }
    h->db = db;
    return h;
}

void search_close(void *handle) {
    SearchHandle *h = (SearchHandle *)handle;
    if (!h) return;
    sqlite3_close(h->db);
    free(h);
}

static int write_cell(char *out, int cap, int pos, const char *s) {
    int n = (int)strlen(s ? s : "");
    if (pos + n + 1 >= cap) return -1;
    memcpy(out + pos, s ? s : "", n);
    out[pos + n] = 0;
    return pos + n + 1;
}

static int run_rows(sqlite3_stmt *st, char *out, int cap) {
    int pos = 0;
    int rows = 0;
    while (sqlite3_step(st) == SQLITE_ROW) {
        const char *u = (const char *)sqlite3_column_text(st, 0);
        const char *t = (const char *)sqlite3_column_text(st, 1);
        int p = write_cell(out, cap, pos, u ? u : "");
        if (p < 0) break;
        pos = p;
        p = write_cell(out, cap, pos, t ? t : "");
        if (p < 0) break;
        pos = p;
        rows++;
    }
    if (rows == 0) { out[0] = 0; return 0; }
    return pos; /* NUL-separated u,t pairs ending in NUL */
}

int search_query(void *handle, const char *query, int limit, char *out, int outcap) {
    if (!handle || !query || !out || outcap < 2) return -1;
    SearchHandle *h = (SearchHandle *)handle;
    sqlite3_stmt *st = NULL;
    char *q = strdup(query);
    if (!q) return -1;
    /* trim */
    char *s = q;
    while (*s && isspace((unsigned char)*s)) s++;
    char *end = s + strlen(s);
    while (end > s && isspace((unsigned char)end[-1])) *--end = 0;
    int rc = -1;
    int all_digits = *s != 0;
    for (char *p = s; *p; p++) if (!isdigit((unsigned char)*p)) { all_digits = 0; break; }
    int is_doi = (strncmp(s, "10.", 3) == 0 && strchr(s, '/') != NULL && strchr(s, ' ') == NULL);
    if (all_digits) {
        if (sqlite3_prepare_v2(h->db, "SELECT d.u,d.t FROM exact_rec e JOIN docs d ON d.id=e.doc_id WHERE e.id=? LIMIT 1", -1, &st, NULL) == SQLITE_OK) {
            sqlite3_bind_text(st, 1, s, -1, SQLITE_TRANSIENT);
            rc = run_rows(st, out, outcap);
            sqlite3_finalize(st);
        }
    } else if (is_doi) {
        char low[512]; lower_copy(low, s, sizeof(low));
        if (sqlite3_prepare_v2(h->db, "SELECT d.u,d.t FROM exact_doi e JOIN docs d ON d.id=e.doc_id WHERE e.doi=? LIMIT 1", -1, &st, NULL) == SQLITE_OK) {
            sqlite3_bind_text(st, 1, low, -1, SQLITE_TRANSIENT);
            rc = run_rows(st, out, outcap);
            sqlite3_finalize(st);
        }
    } else {
        /* Build quoted AND terms, prefixing the last term with * (>=3 chars). */
        char expr[1024]; int elen = 0; expr[0] = 0;
        const char *p = s;
        int ntokens = 0;
        char tokens[32][80]; int tlens[32];
        while (*p && ntokens < 32) {
            while (*p && !is_token_char((unsigned char)*p)) p++;
            if (!*p) break;
            int n = 0;
            while (*p && is_token_char((unsigned char)*p) && n < 79) tokens[ntokens][n++] = *p++;
            tokens[ntokens][n] = 0; tlens[ntokens] = n; ntokens++;
        }
        for (int i = 0; i < ntokens; i++) {
            if (i) { elen += snprintf(expr + elen, sizeof(expr) - elen, " AND "); }
            elen += snprintf(expr + elen, sizeof(expr) - elen, "\"%.*s\"%s", tlens[i], tokens[i],
                             (i == ntokens - 1 && tlens[i] >= 3) ? "*" : "");
            if (elen >= (int)sizeof(expr) - 4) break;
        }
        if (ntokens > 0 && sqlite3_prepare_v2(h->db,
            "SELECT d.u,d.t FROM fts JOIN docs d ON d.id=fts.rowid WHERE fts MATCH ? ORDER BY bm25(fts,8.0,4.0,1.0) LIMIT ?", -1, &st, NULL) == SQLITE_OK) {
            sqlite3_bind_text(st, 1, expr, -1, SQLITE_TRANSIENT);
            sqlite3_bind_int(st, 2, limit > 0 ? limit : 50);
            rc = run_rows(st, out, outcap);
            sqlite3_finalize(st);
        }
    }
    free(q);
    return rc;
}
