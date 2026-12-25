package extplugin

// 从插件市场装插件、查更新、更新（设计稿第 4 节）：包从 gakumas.wiki 下载，按目录里的 sha256 核对，
// 解开后交给和 GitHub 安装同一套流程（装上要用户同意、覆盖同 id 要确认、更新留备份）。来源记成 market，
// 更新检查看市场目录里的版本，不查 GitHub Release。

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

// SourceMarket 是从插件市场装的插件的来源类型（Source.Type）。
const SourceMarket = "market"

// marketClient 是连市场用的客户端：跳转只许跳到 trustedMarketURL。
func (f fetcher) marketClient(timeout time.Duration) *http.Client {
	client := f.httpClient()
	client.CheckRedirect = func(r *http.Request, via []*http.Request) error {
		if len(via) >= 5 || !trustedMarketURL(r.URL.String()) {
			return errors.New("市场地址跳到了别处，不用")
		}
		return nil
	}
	client.Timeout = timeout
	return client
}

// marketGet 从市场下载一个文件（超过 limit 报错）。
func (f fetcher) marketGet(ctx context.Context, rawURL string, limit int64) ([]byte, error) {
	if !trustedMarketURL(rawURL) {
		return nil, fmt.Errorf("市场地址 %q 不是 gakumas.wiki 的 https 地址", rawURL)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "hiro-console")
	resp, err := f.marketClient(2 * time.Minute).Do(req)
	if err != nil {
		return nil, fmt.Errorf("连不上插件市场：%w", err)
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusNotFound:
		return nil, errors.New("插件市场上找不到这个包（可能下架或被屏蔽了），刷新目录再试")
	case resp.StatusCode/100 != 2:
		return nil, fmt.Errorf("插件市场返回 %s", resp.Status)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return nil, fmt.Errorf("下载中断：%w", err)
	}
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("插件包太大（超过 %d MB）", limit>>20)
	}
	return b, nil
}

// marketEntry 是目录里这个插件的最新审核版（被屏蔽、目录里没有时报错）。
func (m *Manager) marketEntry(id string) (MarketEntry, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if why := m.marketBlockedLocked(id); why != "" {
		return MarketEntry{}, fmt.Errorf("「%s」已被插件市场屏蔽：%s", id, why)
	}
	for _, e := range m.market.Plugins {
		if e.ID == id {
			return e, nil
		}
	}
	return MarketEntry{}, fmt.Errorf("插件市场里没有 %s（刷新一下目录再试）", id)
}

// marketPackageURL 是某一版的包地址
func marketPackageURL(id, ver string) string {
	return marketAPI() + "/" + url.PathEscape(id) + "/versions/" + url.PathEscape(ver) + "/plugin.zip"
}

// marketPageURL 是插件在网页上的详情页（更新提示里「看说明」用）
func marketPageURL(id string) string {
	return strings.TrimSuffix(marketAPI(), "/api/plugins") + "/plugins/" + url.PathEscape(id)
}

// stageMarket 下载 e 那一版的包、按目录里的 sha256 核对、解到 .staging，核对包里 plugin.json 的 id / 版本。
func (m *Manager) stageMarket(ctx context.Context, f fetcher, e MarketEntry) (string, *Manifest, error) {
	if !safeVersion(e.Version) || !safeVersion(e.ID) {
		return "", nil, fmt.Errorf("插件 id %q 或版本 %q 里有不能用在目录名里的字符", e.ID, e.Version)
	}
	b, err := f.marketGet(ctx, marketPackageURL(e.ID, e.Version), maxZipBytes)
	if err != nil {
		return "", nil, err
	}
	sum := sha256.Sum256(b)
	if got := hex.EncodeToString(sum[:]); !strings.EqualFold(got, e.SHA256) {
		return "", nil, fmt.Errorf("%s %s 的包校验不对（下载可能坏了），没有安装", e.ID, e.Version)
	}
	if err := os.MkdirAll(m.stagingDir(), 0o755); err != nil {
		return "", nil, err
	}
	stage, err := os.MkdirTemp(m.stagingDir(), e.ID+"-"+e.Version+"~")
	if err != nil {
		return "", nil, err
	}
	fail := func(err error) (string, *Manifest, error) {
		_ = os.RemoveAll(stage)
		return "", nil, err
	}
	if err := unzipTo(b, stage); err != nil {
		return fail(err)
	}
	man, err := LoadManifest(stage)
	if err != nil {
		return fail(err)
	}
	if man.ID != e.ID || man.Version != e.Version {
		return fail(errors.New("包里的插件 id 或版本和市场目录里的不一样"))
	}
	if err := writePackageList(stage); err != nil {
		return fail(err)
	}
	return stage, man, nil
}

// InstallFromMarket 从插件市场装 id 的最新审核版（目录用上次刷新的）。和从 GitHub 装一样：装上以后要用户同意才启用，
// 已经装着 id 一样的插件时不装（要覆盖得在管理插件页确认）。
func (m *Manager) InstallFromMarket(ctx context.Context, id string) (*Manifest, error) {
	p, err := m.prepareMarketInstall(ctx, id)
	if err != nil {
		return nil, err
	}
	return m.installPrepared(p)
}

// prepareMarketInstall 下载、校验、解到 .staging（不动装着的插件，不拿 op）。
func (m *Manager) prepareMarketInstall(ctx context.Context, id string) (*preparedInstall, error) {
	e, err := m.marketEntry(id)
	if err != nil {
		return nil, err
	}
	if err := checkRequire(e.Manifest.Requires.Hiro, m.AppVersion); err != nil {
		return nil, err
	}
	stage, man, err := m.stageMarket(ctx, m.fetcher(), e)
	if err != nil {
		return nil, err
	}
	if err := checkRequire(man.Requires.Hiro, m.AppVersion); err != nil {
		_ = os.RemoveAll(stage)
		return nil, err
	}
	p := &preparedInstall{stage: stage, man: man, src: Source{Type: SourceMarket, Release: e.Version}}
	m.mu.Lock()
	m.initLocked()
	if cur := m.installed[man.ID]; cur != nil {
		p.replaces, p.replacesSrc = cur, m.sources[man.ID]
	}
	m.mu.Unlock()
	return p, nil
}

// marketUpdate 按市场目录看 cur 有没有新版本（ok=false：没有、跳过了、目录里没有它）。
// 按目录里的权限摘要（服务器给 acts / command / 工具 / 上下文 / 面板 / 接管 / 隐藏信息）比；更新时还会按包里的清单再核一次，
// 同意范围盖不住就停用等重新同意。
func (m *Manager) marketUpdate(src Source, cur *Manifest, ap *Approval, appVersion string) (UpdateInfo, bool) {
	e, err := m.marketEntry(cur.ID)
	if err != nil {
		return UpdateInfo{}, false
	}
	if c, ok := CompareVersions(e.Version, cur.Version); ok && c <= 0 || !ok && e.Version == cur.Version {
		return UpdateInfo{}, false
	}
	if src.Skip != "" && src.Skip == e.Version {
		return UpdateInfo{}, false
	}
	u := UpdateInfo{Version: e.Version, Tag: e.Version, URL: marketPageURL(e.ID)}
	if err := checkRequire(e.Manifest.Requires.Hiro, appVersion); err != nil {
		u.Blocked = err.Error()
	}
	diffPerms(&u, cur, ap, e.Manifest.asManifest(), len(e.Manifest.Command) > 0)
	return u, true
}

// prepareMarketUpdate 是 prepareUpdate 的市场版：want 是用户看过的那一版（为空装此刻的最新审核版）。
func (m *Manager) prepareMarketUpdate(ctx context.Context, id, want string, cur *Manifest, appVersion string) (*preparedUpdate, error) {
	e, err := m.marketEntry(id)
	if err != nil {
		return nil, err
	}
	if want != "" && e.Version != want {
		return nil, &errReleaseChanged{tag: e.Version}
	}
	if c, ok := CompareVersions(e.Version, cur.Version); !ok || c <= 0 {
		return nil, fmt.Errorf("已经是最新版（%s）", cur.Version)
	}
	if err := checkRequire(e.Manifest.Requires.Hiro, appVersion); err != nil {
		return nil, err
	}
	stage, man, err := m.stageMarket(ctx, m.fetcher(), e)
	if err != nil {
		return nil, err
	}
	if err := checkRequire(man.Requires.Hiro, appVersion); err != nil {
		_ = os.RemoveAll(stage)
		return nil, err
	}
	return &preparedUpdate{id: id, stage: stage, from: cur.Version, tag: e.Version}, nil
}
