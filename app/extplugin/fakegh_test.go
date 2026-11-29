package extplugin

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io/fs"
	"net/http"
	"net/http/httptest"
	"os"
	"sort"
	"strings"
	"sync"
	"testing"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 假的 GitHub：/repos/<owner>/<repo>/releases 给发布列表，/dl/... 给资源（插件更新设计「测试与验收」）。

type zipEntry struct {
	name    string
	body    string
	mode    fs.FileMode
	symlink bool
}

type fakeRel struct {
	Tag      string
	Pre      bool
	Draft    bool
	Body     string
	Manifest map[string]any            // 发布里单独那份 plugin.json（nil：不放）
	Inner    map[string]any            // plugin.zip 里的 plugin.json（nil：和 Manifest 一样）
	Files    map[string]string         // plugin.zip 里的其他文件
	Platform map[string]map[string]any // 「linux-amd64」→ 那个平台包里的 plugin.json
	Extra    []zipEntry                // plugin.zip 里另加的项（坏路径、符号链接）
	NoZip    bool
	NoDigest bool // 资源不带 digest
	Sums     bool // 放 SHA256SUMS.txt（NoDigest 时用它校验）
	BadSum   bool // 给错的校验值
}

type fakeGH struct {
	t    *testing.T
	srv  *httptest.Server
	mu   sync.Mutex
	rels map[string][]*fakeRel
	hits map[string]int // 路径 → 次数
	blob map[string][]byte
	// deny 是路径前缀 → 状态码（造出 403 限流、500 之类）；redir 是路径 → 跳转到的地址。
	deny  map[string]int
	redir map[string]string
}

// setDeny 让以 prefix 开头的请求都返回 status（status 为 0 时去掉）。
func (g *fakeGH) setDeny(prefix string, status int) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if status == 0 {
		delete(g.deny, prefix)
		return
	}
	g.deny[prefix] = status
}

func newFakeGH(t *testing.T) *fakeGH {
	t.Helper()
	g := &fakeGH{t: t, rels: map[string][]*fakeRel{}, hits: map[string]int{}, blob: map[string][]byte{}, deny: map[string]int{}, redir: map[string]string{}}
	g.srv = httptest.NewServer(http.HandlerFunc(g.serve))
	t.Cleanup(g.srv.Close)
	t.Setenv("HIRO_GITHUB_API", g.srv.URL)
	return g
}

func (g *fakeGH) add(repo string, r *fakeRel) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.rels[repo] = append(g.rels[repo], r)
}

func (g *fakeGH) count(prefix string) int {
	g.mu.Lock()
	defer g.mu.Unlock()
	n := 0
	for p, c := range g.hits {
		if strings.HasPrefix(p, prefix) {
			n += c
		}
	}
	return n
}

func zipOf(t *testing.T, files map[string]string, extra []zipEntry) []byte {
	t.Helper()
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	names := make([]string, 0, len(files))
	for n := range files {
		names = append(names, n)
	}
	sort.Strings(names)
	for _, n := range names {
		hdr := &zip.FileHeader{Name: n, Method: zip.Deflate}
		mode := fs.FileMode(0o644)
		if strings.HasPrefix(n, "bin/") {
			mode = 0o755
		}
		hdr.SetMode(mode)
		w, err := zw.CreateHeader(hdr)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = w.Write([]byte(files[n]))
	}
	for _, e := range extra {
		hdr := &zip.FileHeader{Name: e.name, Method: zip.Store}
		switch {
		case e.symlink:
			hdr.SetMode(fs.ModeSymlink | 0o777)
		case e.mode != 0:
			hdr.SetMode(e.mode)
		default:
			hdr.SetMode(0o644)
		}
		w, err := zw.CreateHeader(hdr)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = w.Write([]byte(e.body))
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

func mustJSON(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

// assets 做出一个发布的资源（内容存进 blob），返回给 API 的列表。
func (g *fakeGH) assets(repo string, r *fakeRel) []map[string]any {
	base := g.srv.URL + "/dl/" + repo + "/" + r.Tag + "/"
	var out []map[string]any
	sums := ""
	put := func(name string, b []byte, checksum bool) {
		g.blob[base+name] = b
		sum := sha256.Sum256(b)
		hexSum := hex.EncodeToString(sum[:])
		if r.BadSum {
			hexSum = strings.Repeat("0", 64)
		}
		a := map[string]any{"name": name, "browser_download_url": base + name, "size": len(b)}
		if checksum && !r.NoDigest {
			a["digest"] = "sha256:" + hexSum
		}
		if checksum {
			sums += hexSum + "  " + name + "\n"
		}
		out = append(out, a)
	}
	if r.Manifest != nil {
		put("plugin.json", []byte(mustJSON(r.Manifest)), true)
	}
	if !r.NoZip {
		inner := r.Inner
		if inner == nil {
			inner = r.Manifest
		}
		files := map[string]string{"plugin.json": mustJSON(inner)}
		for k, v := range r.Files {
			files[k] = v
		}
		put("plugin.zip", zipOf(g.t, files, r.Extra), true)
	}
	plats := make([]string, 0, len(r.Platform))
	for p := range r.Platform {
		plats = append(plats, p)
	}
	sort.Strings(plats)
	for _, p := range plats {
		files := map[string]string{"plugin.json": mustJSON(r.Platform[p]), "bin/run": "#!/bin/sh\n"}
		put("plugin-"+p+".zip", zipOf(g.t, files, nil), true)
	}
	if r.Sums {
		put("SHA256SUMS.txt", []byte(sums), false)
	}
	return out
}

func (g *fakeGH) serve(w http.ResponseWriter, req *http.Request) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.hits[req.URL.Path]++
	for prefix, status := range g.deny {
		if strings.HasPrefix(req.URL.Path, prefix) {
			w.WriteHeader(status)
			return
		}
	}
	if to, ok := g.redir[req.URL.Path]; ok {
		http.Redirect(w, req, to, http.StatusFound)
		return
	}
	if b, ok := g.blob[g.srv.URL+req.URL.Path]; ok {
		_, _ = w.Write(b)
		return
	}
	rest, ok := strings.CutPrefix(req.URL.Path, "/repos/")
	repo, ok2 := strings.CutSuffix(rest, "/releases")
	if !ok || !ok2 {
		http.NotFound(w, req)
		return
	}
	rels, ok := g.rels[repo]
	if !ok {
		http.NotFound(w, req)
		return
	}
	var list []map[string]any
	for i := len(rels) - 1; i >= 0; i-- { // 新的在前，和 GitHub 一样
		r := rels[i]
		list = append(list, map[string]any{"tag_name": r.Tag, "name": r.Tag, "body": r.Body, "draft": r.Draft,
			"prerelease": r.Pre, "html_url": "https://github.com/" + repo + "/releases/tag/" + r.Tag, "assets": g.assets(repo, r)})
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(list)
}

// demoManifest 是假插件的清单（command 是测试程序本身，EXTPLUGIN_FAKE=1 时当插件跑）。
func demoManifest(version string, acts ...string) map[string]any {
	exe, _ := os.Executable()
	if acts == nil {
		acts = []string{"run start daily"}
	}
	return map[string]any{
		"id": "demo", "name": "示例插件", "version": version, "command": []string{exe}, "acts": acts,
		"contributes": map[string]any{
			"tools":  []any{map[string]any{"name": "echo", "help": "回声"}},
			"panels": []any{map[string]any{"route": "", "title": "示例", "kind": "native"}},
		},
	}
}

func ghManager(t *testing.T) *Manager {
	t.Helper()
	t.Setenv("EXTPLUGIN_FAKE", "1")
	m := &Manager{Home: t.TempDir(), Reg: &plugin.Registry{}, GOOS: "linux", GOARCH: "amd64", AppVersion: "0.2.0"}
	m.Load()
	t.Cleanup(m.Close)
	return m
}

func rel(tag string, man map[string]any) *fakeRel {
	return &fakeRel{Tag: tag, Manifest: man, Body: "## " + tag + "\n- 改了一些东西", Files: map[string]string{"main.txt": "代码 " + tag}}
}
