package extplugin

import (
	"archive/zip"
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"reflect"
	"regexp"
	"strings"
	"time"
)

// 从 GitHub Release 装插件（插件更新设计 §1、§4）：每个 Release 带一份单独的 plugin.json 和插件包
// plugin.zip（或按平台的 plugin-<系统>-<架构>.zip），包按资源的 digest 或 SHA256SUMS.txt 校验。

// githubAPI 是 GitHub API 根地址：环境变量 HIRO_GITHUB_API 可换（测试用本机假服务），缺省 https://api.github.com。
func githubAPI() string {
	if v := strings.TrimRight(strings.TrimSpace(os.Getenv("HIRO_GITHUB_API")), "/"); v != "" {
		return v
	}
	return "https://api.github.com"
}

// 下载上限：清单 1 MB，插件包 256 MB，解开后 1 GB、最多 2 万个文件。
const (
	maxManifestBytes = 1 << 20
	maxZipBytes      = 256 << 20
	maxUnzipBytes    = 1 << 30
	maxUnzipFiles    = 20000
)

var repoRe = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$`)

// normalizeRepo 认 owner/repo，也认 https://github.com/owner/repo(.git)。
func normalizeRepo(s string) (string, error) {
	s = strings.TrimSpace(s)
	for _, p := range []string{"https://github.com/", "http://github.com/", "github.com/"} {
		s = strings.TrimPrefix(s, p)
	}
	s = strings.TrimSuffix(strings.TrimSuffix(s, "/"), ".git")
	if !repoRe.MatchString(s) || strings.Contains(s, "..") {
		return "", fmt.Errorf("仓库要写成 owner/repo：%q", s)
	}
	return s, nil
}

type ghAsset struct {
	Name   string `json:"name"`
	URL    string `json:"browser_download_url"`
	Digest string `json:"digest"`
	Size   int64  `json:"size"`
}

type ghRelease struct {
	Tag        string    `json:"tag_name"`
	Name       string    `json:"name"`
	Body       string    `json:"body"`
	Draft      bool      `json:"draft"`
	Prerelease bool      `json:"prerelease"`
	HTMLURL    string    `json:"html_url"`
	Assets     []ghAsset `json:"assets"`
}

func (r *ghRelease) asset(name string) *ghAsset {
	for i := range r.Assets {
		if r.Assets[i].Name == name {
			return &r.Assets[i]
		}
	}
	return nil
}

// fetcher 管和 GitHub 打交道（测试里 HTTP 客户端、平台可换）。
type fetcher struct {
	client     *http.Client
	goos, arch string
}

// httpClient 是下载用的客户端：跳转只许跳到 GitHub 的 https 地址（不许降成 http、不许跳去别的网站），
// 不然中间人把跳转降成 http，就能把包、SHA256SUMS.txt 和 plugin.json 一起换掉，三者互相对得上。
func (f fetcher) httpClient() *http.Client {
	c := &http.Client{Timeout: 2 * time.Minute}
	if f.client != nil {
		cp := *f.client
		c = &cp
	}
	c.CheckRedirect = func(req *http.Request, via []*http.Request) error {
		if len(via) >= 10 {
			return errors.New("跳转次数太多")
		}
		if !trustedURL(req.URL) {
			return fmt.Errorf("下载地址跳到了 %s，不是 GitHub 的 https 地址，不下载", req.URL.Redacted())
		}
		return nil
	}
	return c
}

// trustedURL 是能不能从这个地址下载：https 的 github.com、api.github.com、*.githubusercontent.com；
// HIRO_GITHUB_API 换了地址（测试用的本机假服务）时，和它同协议同主机的也认。
func trustedURL(u *url.URL) bool {
	if u == nil {
		return false
	}
	if u.Scheme == "https" && (u.Port() == "" || u.Port() == "443") {
		h := strings.ToLower(u.Hostname())
		if h == "github.com" || h == "api.github.com" || strings.HasSuffix(h, ".githubusercontent.com") {
			return true
		}
	}
	if v := strings.TrimSpace(os.Getenv("HIRO_GITHUB_API")); v != "" {
		if base, err := url.Parse(v); err == nil && base.Host != "" && base.Scheme == u.Scheme && base.Host == u.Host {
			return true
		}
	}
	return false
}

func (f fetcher) get(ctx context.Context, rawURL string, limit int64, accept string) ([]byte, error) {
	u, err := url.Parse(rawURL)
	if err != nil || !trustedURL(u) {
		return nil, fmt.Errorf("地址 %q 不是 GitHub 的 https 地址，不下载", rawURL)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return nil, err
	}
	if accept != "" {
		req.Header.Set("Accept", accept)
	}
	req.Header.Set("User-Agent", "hiro-console")
	resp, err := f.httpClient().Do(req)
	if err != nil {
		return nil, fmt.Errorf("连不上 GitHub：%w", err)
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusNotFound:
		return nil, errors.New("找不到（仓库不存在、是私有的，或还没发 Release）")
	case resp.StatusCode == http.StatusForbidden || resp.StatusCode == http.StatusTooManyRequests:
		return nil, errors.New("GitHub 暂时拒绝了请求（可能是一小时内查得太多），过一会儿再试")
	case resp.StatusCode/100 != 2:
		return nil, fmt.Errorf("GitHub 返回 %s", resp.Status)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return nil, fmt.Errorf("下载中断：%w", err)
	}
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("文件太大（超过 %d MB）", limit>>20)
	}
	return b, nil
}

// latest 是仓库里该装的那个 Release：版本号最高的、不是草稿的；channel 不是 prerelease 时不要预发布。
// 标签认不出版本号的跳过。
func (f fetcher) latest(ctx context.Context, repo, channel string) (*ghRelease, error) {
	b, err := f.get(ctx, githubAPI()+"/repos/"+repo+"/releases?per_page=30", 8<<20, "application/vnd.github+json")
	if err != nil {
		return nil, fmt.Errorf("查 %s 的发布失败：%w", repo, err)
	}
	var list []ghRelease
	if err := json.Unmarshal(b, &list); err != nil {
		return nil, fmt.Errorf("GitHub 返回的发布列表读不懂：%w", err)
	}
	var best *ghRelease
	for i := range list {
		r := &list[i]
		if r.Draft || (r.Prerelease && channel != ChannelPrerelease) {
			continue
		}
		if _, ok := parseSemver(r.Tag); !ok {
			continue
		}
		if best == nil {
			best = r
			continue
		}
		if c, _ := CompareVersions(r.Tag, best.Tag); c > 0 {
			best = r
		}
	}
	if best == nil {
		if channel == ChannelPrerelease {
			return nil, fmt.Errorf("%s 还没有发布带版本号的 Release", repo)
		}
		return nil, fmt.Errorf("%s 还没有发布带版本号的正式版 Release", repo)
	}
	return best, nil
}

// releaseManifest 读 Release 里单独那份 plugin.json，查清单规则、版本号和标签一致。raw 是原文（之后和包里的比）。
func (f fetcher) releaseManifest(ctx context.Context, rel *ghRelease) (man *Manifest, raw []byte, err error) {
	a := rel.asset("plugin.json")
	if a == nil {
		return nil, nil, fmt.Errorf("发布 %s 里没有 plugin.json，不像是初星助手的插件", rel.Tag)
	}
	raw, err = f.get(ctx, a.URL, maxManifestBytes, "application/octet-stream")
	if err != nil {
		return nil, nil, fmt.Errorf("下载 plugin.json 失败：%w", err)
	}
	man, err = manifestFromBytes(raw)
	if err != nil {
		return nil, nil, err
	}
	if strings.TrimPrefix(rel.Tag, "v") != man.Version {
		return nil, nil, fmt.Errorf("plugin.json 里的版本 %q 和发布标签 %s 对不上", man.Version, rel.Tag)
	}
	if _, ok := parseSemver(man.Version); !ok || !safeVersion(man.Version) {
		return nil, nil, fmt.Errorf("插件版本 %q 不是 1.2.3 这样的写法", man.Version)
	}
	return man, raw, nil
}

// manifestFromBytes 在临时目录里按 LoadManifest 的规则校验一份清单（网页面板之类的路径规则也照查）。
func manifestFromBytes(raw []byte) (*Manifest, error) {
	dir, err := os.MkdirTemp("", "hiro-plugin-manifest-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	if err := os.WriteFile(filepath.Join(dir, "plugin.json"), raw, 0o600); err != nil {
		return nil, err
	}
	m, err := LoadManifest(dir)
	if err != nil {
		return nil, err
	}
	m.Dir = ""
	return m, nil
}

// pickPackage 选本平台的包：有 plugin-<系统>-<架构>.zip 就用它，没有用 plugin.zip。
func (f fetcher) pickPackage(rel *ghRelease) (a *ghAsset, platform bool, err error) {
	if a := rel.asset("plugin-" + f.goos + "-" + f.arch + ".zip"); a != nil {
		return a, true, nil
	}
	if a := rel.asset("plugin.zip"); a != nil {
		return a, false, nil
	}
	return nil, false, fmt.Errorf("发布 %s 里没有 plugin.zip，也没有这台电脑能用的 plugin-%s-%s.zip", rel.Tag, f.goos, f.arch)
}

// expectedSHA 是包的 SHA256：先看资源自带的 digest，没有就看 Release 里的 SHA256SUMS.txt（weak 为 true：
// 校验值和包走同一条下载链路，只防下载坏了，界面上要说一声）；都没有就报错。
func (f fetcher) expectedSHA(ctx context.Context, rel *ghRelease, a *ghAsset) (sum string, weak bool, err error) {
	if d, ok := strings.CutPrefix(strings.TrimSpace(a.Digest), "sha256:"); ok && len(d) == 64 {
		return strings.ToLower(d), false, nil
	}
	for _, name := range []string{"SHA256SUMS.txt", "SHA256SUMS"} {
		sums := rel.asset(name)
		if sums == nil {
			continue
		}
		b, err := f.get(ctx, sums.URL, maxManifestBytes, "application/octet-stream")
		if err != nil {
			return "", false, fmt.Errorf("下载 %s 失败：%w", name, err)
		}
		if h := sumFor(b, a.Name); h != "" {
			return h, true, nil
		}
		return "", false, fmt.Errorf("%s 里没有 %s 的校验值", name, a.Name)
	}
	return "", false, errors.New("这个插件的发布没有校验信息（资源没有 digest，也没有 SHA256SUMS.txt），不能安装")
}

// sumFor 在 sha256sum 格式（「<hex>  <文件名>」，文件名前可以有 *）里找 name 的校验值。
func sumFor(b []byte, name string) string {
	sc := bufio.NewScanner(bytes.NewReader(b))
	for sc.Scan() {
		fields := strings.Fields(sc.Text())
		if len(fields) != 2 || len(fields[0]) != 64 {
			continue
		}
		if strings.TrimPrefix(fields[1], "*") == name {
			if _, err := hex.DecodeString(fields[0]); err == nil {
				return strings.ToLower(fields[0])
			}
		}
	}
	return ""
}

// fetchPackage 下载本平台的包、校验 SHA256、解到 dest（不存在或是空目录），再查包里的 plugin.json 和单独那份一致。
// 返回包里的清单；weak 是只按 SHA256SUMS.txt 核对的（资源没有 digest）。出错时 dest 里可能留着半截，调用方删。
func (f fetcher) fetchPackage(ctx context.Context, rel *ghRelease, raw []byte, dest string) (man *Manifest, weak bool, err error) {
	a, platform, err := f.pickPackage(rel)
	if err != nil {
		return nil, false, err
	}
	want, weak, err := f.expectedSHA(ctx, rel, a)
	if err != nil {
		return nil, false, err
	}
	b, err := f.get(ctx, a.URL, maxZipBytes, "application/octet-stream")
	if err != nil {
		return nil, false, fmt.Errorf("下载 %s 失败：%w", a.Name, err)
	}
	sum := sha256.Sum256(b)
	if got := hex.EncodeToString(sum[:]); got != want {
		return nil, false, fmt.Errorf("%s 校验不对（下载可能坏了），没有安装", a.Name)
	}
	if err := unzipTo(b, dest); err != nil {
		return nil, false, err
	}
	inner, err := os.ReadFile(filepath.Join(dest, "plugin.json"))
	if err != nil {
		return nil, false, fmt.Errorf("%s 的根上没有 plugin.json", a.Name)
	}
	if err := sameRelease(raw, inner, platform); err != nil {
		return nil, false, fmt.Errorf("%s：%w", a.Name, err)
	}
	man, err = LoadManifest(dest)
	if err != nil {
		return nil, false, err
	}
	return man, weak, nil
}

// sameRelease 是包里的清单和 Release 单独那份一样；按平台的包只许 command 不同。
func sameRelease(release, inner []byte, platform bool) error {
	var a, b map[string]any
	if json.Unmarshal(release, &a) != nil || json.Unmarshal(inner, &b) != nil {
		return errors.New("包里的 plugin.json 不是合法的 JSON")
	}
	if platform {
		delete(a, "command")
		delete(b, "command")
	}
	if !reflect.DeepEqual(a, b) {
		if platform {
			return errors.New("包里的 plugin.json 和发布里单独那份不一样（按平台的包只许 command 不同）")
		}
		return errors.New("包里的 plugin.json 和发布里单独那份不一样")
	}
	return nil
}

// unzipTo 把 zip 解到 dest：不许绝对路径、「..」、符号链接，保留可执行位；有上限。
func unzipTo(b []byte, dest string) error {
	zr, err := zip.NewReader(bytes.NewReader(b), int64(len(b)))
	if err != nil {
		return fmt.Errorf("插件包不是合法的 zip：%w", err)
	}
	if len(zr.File) > maxUnzipFiles {
		return fmt.Errorf("插件包里的文件太多（%d 个）", len(zr.File))
	}
	if err := os.MkdirAll(dest, 0o755); err != nil {
		return err
	}
	// 解出去的每一项都要落在 cleanDest 下面（zipEntryPath、inside 之外再按前缀核一遍，CodeQL 的 zip slip 检查认这种写法）
	cleanDest := filepath.Clean(dest) + string(os.PathSeparator)
	var total int64
	for _, zf := range zr.File {
		name, err := zipEntryPath(zf.Name)
		if err != nil {
			return err
		}
		if name == "" {
			continue
		}
		mode := zf.Mode()
		if mode&fs.ModeSymlink != 0 {
			return fmt.Errorf("插件包里有符号链接 %q，不能安装", zf.Name)
		}
		target := filepath.Join(dest, filepath.FromSlash(name))
		if !strings.HasPrefix(filepath.Clean(target), cleanDest) || !inside(dest, target) {
			return fmt.Errorf("插件包里有指向目录外的路径 %q，不能安装", zf.Name)
		}
		if mode.IsDir() || strings.HasSuffix(zf.Name, "/") {
			if err := os.MkdirAll(target, 0o755); err != nil {
				return err
			}
			continue
		}
		if !mode.IsRegular() {
			return fmt.Errorf("插件包里有不支持的文件类型 %q", zf.Name)
		}
		if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
			return err
		}
		perm := mode.Perm()
		if perm&0o400 == 0 { // Windows 上打的包常不带权限位
			perm = 0o644
		}
		perm = perm&0o755 | 0o600
		rc, err := zf.Open()
		if err != nil {
			return fmt.Errorf("插件包坏了：%w", err)
		}
		out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_EXCL, perm)
		if err != nil {
			rc.Close()
			return fmt.Errorf("插件包里有重复或冲突的文件 %q：%w", zf.Name, err)
		}
		n, err := io.Copy(out, io.LimitReader(rc, maxUnzipBytes-total+1))
		rc.Close()
		cerr := out.Close()
		total += n
		if err != nil {
			return fmt.Errorf("插件包坏了：%w", err)
		}
		if cerr != nil {
			return cerr
		}
		if total > maxUnzipBytes {
			return errors.New("插件包解开后太大（超过 1 GB）")
		}
	}
	return nil
}

// zipEntryPath 是 zip 里一项的相对路径（斜杠分隔）；绝对路径、带盘符、带反斜杠、含「..」的拒绝。
func zipEntryPath(name string) (string, error) {
	bad := fmt.Errorf("插件包里有指向目录外的路径 %q，不能安装", name)
	if name == "" || strings.ContainsAny(name, "\\\x00") || strings.HasPrefix(name, "/") || strings.Contains(name, ":") {
		return "", bad
	}
	for _, part := range strings.Split(strings.TrimSuffix(name, "/"), "/") {
		if part == ".." {
			return "", bad
		}
	}
	clean := path.Clean(name)
	if clean == "." {
		return "", nil
	}
	if strings.HasPrefix(clean, "../") || clean == ".." || path.IsAbs(clean) {
		return "", bad
	}
	return clean, nil
}
