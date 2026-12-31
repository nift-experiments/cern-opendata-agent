#include <sqlite3.h>
#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    sqlite3 *db;
    sqlite3_stmt *st_rec;
    sqlite3_stmt *st_doi;
    sqlite3_stmt *st_fts;
    sqlite3_stmt *st_doc;
    sqlite3_stmt *st_top;
} SearchHandle;

static int is_token_char(unsigned char c) {
    return isalnum(c) || c == '_' || c == '.' || c == ':' || c == '/' || c == '-';
}
static void lower_copy(char *dst, const char *src, size_t cap) {
    size_t i = 0;
    for (; src[i] && i + 1 < cap; i++) dst[i] = (char)tolower((unsigned char)src[i]);
    dst[i] = 0;
}
static void *prepare_or_null(sqlite3 *db, const char *sql, sqlite3_stmt **out) {
    if (sqlite3_prepare_v2(db, sql, -1, out, NULL) != SQLITE_OK) *out = NULL;
    return out;
}
void *search_open(const char *path) {
    sqlite3 *db = NULL;
    if (sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, NULL) != SQLITE_OK) {
        if (db) sqlite3_close(db);
        return NULL;
    }
    sqlite3_exec(db, "PRAGMA mmap_size=1073741824; PRAGMA cache_size=-65536; PRAGMA query_only=ON;", NULL, NULL, NULL);
    SearchHandle *h = (SearchHandle *)calloc(1, sizeof(SearchHandle));
    if (!h) { sqlite3_close(db); return NULL; }
    h->db = db;
    prepare_or_null(db, "SELECT d.u,d.t FROM exact_rec e JOIN docs d ON d.id=e.doc_id WHERE e.id=? LIMIT 1", &h->st_rec);
    prepare_or_null(db, "SELECT d.u,d.t FROM exact_doi e JOIN docs d ON d.id=e.doc_id WHERE e.doi=? LIMIT 1", &h->st_doi);
    prepare_or_null(db, "WITH top AS MATERIALIZED (SELECT fts.rowid AS id, bm25(fts, 8.0, 4.0, 1.0) AS score FROM fts WHERE fts MATCH ? ORDER BY score, id LIMIT ?) SELECT d.u,d.t FROM top JOIN docs d ON d.id=top.id ORDER BY top.score, top.id", &h->st_fts);
    prepare_or_null(db, "SELECT u,t FROM docs WHERE id=? LIMIT 1", &h->st_doc);
    prepare_or_null(db, "SELECT d.u,d.t FROM term_top tt JOIN docs d ON d.id=tt.doc_id WHERE tt.expr=? ORDER BY tt.rank LIMIT ?", &h->st_top);
    return h;
}
void search_close(void *handle) {
    SearchHandle *h = (SearchHandle *)handle;
    if (!h) return;
    if (h->st_rec) sqlite3_finalize(h->st_rec);
    if (h->st_doi) sqlite3_finalize(h->st_doi);
    if (h->st_fts) sqlite3_finalize(h->st_fts);
    if (h->st_doc) sqlite3_finalize(h->st_doc);
    if (h->st_top) sqlite3_finalize(h->st_top);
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
static int run_rows(sqlite3_stmt *st, char *out, int cap, int col_u, int col_t) {
    int pos = 0, rows = 0;
    while (sqlite3_step(st) == SQLITE_ROW) {
        const char *u = (const char *)sqlite3_column_text(st, col_u);
        const char *t = (const char *)sqlite3_column_text(st, col_t);
        int p = write_cell(out, cap, pos, u ? u : "");
        if (p < 0) break;
        pos = p;
        p = write_cell(out, cap, pos, t ? t : "");
        if (p < 0) break;
        pos = p;
        rows++;
    }
    sqlite3_reset(st); sqlite3_clear_bindings(st);
    if (rows == 0) { out[0] = 0; return 0; }
    return pos;
}

static int run_fts(SearchHandle *h, sqlite3_stmt *st, char *out, int cap) {
    int pos = 0, rows = 0;
    while (sqlite3_step(st) == SQLITE_ROW) {
        sqlite3_int64 id = sqlite3_column_int64(st, 0);
        sqlite3_stmt *d = h->st_doc;
        if (!d) break;
        sqlite3_bind_int64(d, 1, id);
        if (sqlite3_step(d) == SQLITE_ROW) {
            const char *u = (const char *)sqlite3_column_text(d, 0);
            const char *t = (const char *)sqlite3_column_text(d, 1);
            int p = write_cell(out, cap, pos, u ? u : "");
            if (p >= 0) {
                pos = p;
                p = write_cell(out, cap, pos, t ? t : "");
                if (p >= 0) { pos = p; rows++; }
            }
        }
        sqlite3_reset(d);
        if (pos >= cap - 2) break;
    }
    sqlite3_reset(st); sqlite3_clear_bindings(st);
    if (rows == 0) { if (cap > 0) out[0] = 0; return 0; }
    return pos;
}
int search_query(void *handle, const char *query, int limit, char *out, int outcap) {
    if (!handle || !query || !out || outcap < 2) return -1;
    SearchHandle *h = (SearchHandle *)handle;
    char *q = strdup(query);
    if (!q) return -1;
    char *s = q;
    while (*s && isspace((unsigned char)*s)) s++;
    char *end = s + strlen(s);
    while (end > s && isspace((unsigned char)end[-1])) *--end = 0;
    int rc = -1;
    for (char *p = s; *p; p++) {
        if (*p >= 'A' && *p <= 'Z') *p = (char)(*p - 'A' + 'a');
    }
    int all_digits = *s != 0;
    for (char *p = s; *p; p++) if (!isdigit((unsigned char)*p)) { all_digits = 0; break; }
    int is_doi = (strncmp(s, "10.", 3) == 0 && strchr(s, '/') != NULL && strchr(s, ' ') == NULL);
    if (all_digits && h->st_rec) {
        sqlite3_bind_text(h->st_rec, 1, s, -1, SQLITE_TRANSIENT);
        rc = run_rows(h->st_rec, out, outcap, 0, 1);
        if (rc > 0) { free(q); return rc; }
    } else if (is_doi && h->st_doi) {
        char low[512]; lower_copy(low, s, sizeof(low));
        sqlite3_bind_text(h->st_doi, 1, low, -1, SQLITE_TRANSIENT);
        rc = run_rows(h->st_doi, out, outcap, 0, 1);
        if (rc > 0) { free(q); return rc; }
    }
    {
        char elems[32][512]; int etype[32]; int ne = 0;
        const char *p = s;
        while (*p && ne < 32) {
            if (*p == '"') {
                p++;
                char ph[512]; int pl = 0; int any = 0;
                while (*p && *p != '"') {
                    if (is_token_char((unsigned char)*p)) {
                        int n = 0; char tok[160];
                        while (*p && is_token_char((unsigned char)*p) && n < 159) tok[n++] = *p++;
                        tok[n] = 0;
                        if (any && pl < (int)sizeof(ph) - 2) ph[pl++] = ' ';
                        if (pl + n < (int)sizeof(ph) - 1) { memcpy(ph + pl, tok, n); pl += n; }
                        any = 1;
                    } else p++;
                }
                if (*p == '"') p++;
                if (any) { ph[pl] = 0; strncpy(elems[ne], ph, 511); elems[ne][511] = 0; etype[ne++] = 1; }
            } else if (is_token_char((unsigned char)*p)) {
                int n = 0;
                while (*p && is_token_char((unsigned char)*p) && n < 511) elems[ne][n++] = *p++;
                elems[ne][n] = 0; etype[ne++] = 0;
            } else p++;
        }
        char expr[2048]; int elen = 0; expr[0] = 0;
        for (int i = 0; i < ne; i++) {
            if (i) elen += snprintf(expr + elen, sizeof(expr) - elen, " AND ");
            int prefix = (i == ne - 1 && etype[i] == 0 && (int)strlen(elems[i]) >= 3);
            elen += snprintf(expr + elen, sizeof(expr) - elen, "\"%s\"%s", elems[i], prefix ? "*" : "");
            if (elen >= (int)sizeof(expr) - 8) break;
        }
        if (ne > 0 && h->st_fts) {
            int lim = limit > 0 ? limit : 50;
            rc = 0;
            if (h->st_top && lim <= 200) {
                sqlite3_bind_text(h->st_top, 1, expr, -1, SQLITE_TRANSIENT);
                sqlite3_bind_int(h->st_top, 2, lim);
                rc = run_rows(h->st_top, out, outcap, 0, 1);
            }
            if (rc <= 0) {
                sqlite3_bind_text(h->st_fts, 1, expr, -1, SQLITE_TRANSIENT);
                sqlite3_bind_int(h->st_fts, 2, lim);
                rc = run_rows(h->st_fts, out, outcap, 0, 1);
            }
        }
    }
    free(q);
    return rc;
}
