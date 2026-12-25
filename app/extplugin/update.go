package extplugin

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"time"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// 插件更新设计 §4–§6：从 GitHub 装、检查新版本、更新（留备份、搬运行时文件、按同意范围决定启不启用）、退回上一版。

// ErrLiveJob 是有局在跑时拒绝更新 / 回退（插件可能正被这局用）。
var ErrLiveJob = errors.New("正在打局，打完再更新")

// errLiveChange 是有局在跑时拒绝安装（覆盖同 id 的插件）、卸载。
var errLiveChange = errors.New("正在打局，打完再安装或卸载插件")

// checkEvery 是自动检查的间隔（一天最多一次）；checkDelay 是启动后多久查第一次；
// retryAfter 是有插件没查到（断网、GitHub 限流）时多久以后再查（后台每小时看一眼，到点就查）。
const (
	checkEvery = 24 * time.Hour
	checkDelay = time.Minute
	retryAfter = 30 * time.Minute
)

// liveJob 是有局在跑，或点了「开始」、确认卡还在等（局马上要起来）。只能在界面线程调。
func liveJob(h plugin.Host) bool { return h != nil && (h.LiveJob() != "" || h.Pending()) }

// weakNote 是包没有 GitHub 记的 digest、只按发布里附带的 SHA256SUMS.txt 核对时的提示。
const weakNote = "这个发布的包没有 GitHub 记的校验值，只按发布里附带的 SHA256SUMS.txt 核对过。"

// preparedInstall 是从 GitHub 下载、校验好、放在 .staging 里等着装进去的插件。
type preparedInstall struct {
	stage string
	man   *Manifest
	src   Source
	weak  bool // 包没有 digest，只按 SHA256SUMS.txt 核对
	// replaces 是 id 一样、已经装着的插件（没有为 nil）：装进去会覆盖它，要先问用户。
	replaces    *Manifest
	replacesSrc Source
}

// InstallFromGitHub 从 GitHub 仓库 owner/repo 的最新 Release 装插件（channel 为 prerelease 时包含预发布）。
// 和从文件夹装一样：装上以后要用户同意才启用。已经装着 id 一样的插件时不装（要覆盖得在管理插件页确认）。
func (m *Manager) InstallFromGitHub(ctx context.Context, repo, channel string) (*Manifest, error) {
	p, err := m.prepareInstall(ctx, repo, channel)
	if err != nil {
		return nil, err
	}
	return m.installPrepared(p)
}

// installPrepared 装下载好的插件；已经装着 id 一样的插件时不装（要覆盖得在管理插件页确认）。
func (m *Manager) installPrepared(p *preparedInstall) (*Manifest, error) {
	if p.replaces != nil {
		_ = os.RemoveAll(p.stage)
		return nil, fmt.Errorf("已经装着 id 一样的插件「%s」%s，要覆盖请在管理插件页确认", p.replaces.Name, p.replaces.Version)
	}
	return m.finishInstall(p, false)
}

// prepareInstall 查最新的 Release、下载、校验、解到 .staging（不动装着的插件，不拿 op：下载慢，别让界面线程等）。
func (m *Manager) prepareInstall(ctx context.Context, repo, channel string) (*preparedInstall, error) {
	repo, err := normalizeRepo(repo)
	if err != nil {
		return nil, err
	}
	if channel != ChannelPrerelease {
		channel = ChannelStable
	}
	f := m.fetcher()
	rel, err := f.latest(ctx, repo, channel)
	if err != nil {
		return nil, err
	}
	man, raw, err := f.releaseManifest(ctx, rel)
	if err != nil {
		return nil, err
	}
	if err := checkRequire(man.Requires.Hiro, m.AppVersion); err != nil {
		return nil, err
	}
	stage, weak, err := m.stage(ctx, f, rel, raw, man)
	if err != nil {
		return nil, err
	}
	p := &preparedInstall{stage: stage, man: man, weak: weak, src: Source{Type: "github", Repo: repo, Channel: channel, Release: rel.Tag}}
	m.mu.Lock()
	m.initLocked()
	if cur := m.installed[man.ID]; cur != nil {
		p.replaces, p.replacesSrc = cur, m.sources[man.ID]
	}
	m.mu.Unlock()
	return p, nil
}

// finishInstall 把下载好的插件换进 plugins/<id>（dropData 时连 plugin-data/<id> 一起删）。
// 下载以后同 id 的插件变了（装上、换了、卸了）就不装，免得覆盖用户没看到的那一个。
func (m *Manager) finishInstall(p *preparedInstall, dropData bool) (*Manifest, error) {
	m.op.Lock()
	defer m.op.Unlock()
	m.mu.Lock()
	cur := m.installed[p.man.ID]
	m.mu.Unlock()
	if (cur == nil) != (p.replaces == nil) || cur != nil && (cur.Version != p.replaces.Version || cur.Dir != p.replaces.Dir) {
		_ = os.RemoveAll(p.stage)
		return nil, errors.New("同 id 的插件在下载的时候变了，没有安装，请重新安装")
	}
	return m.replaceWith(p.stage, p.man.ID, p.src, dropData)
}

// stage 下载、校验、解开到 .staging/<id>-<版本>~<随机串>，记下包里的文件清单。weak 是包只按 SHA256SUMS.txt 核对。
func (m *Manager) stage(ctx context.Context, f fetcher, rel *ghRelease, raw []byte, man *Manifest) (dir string, weak bool, err error) {
	if !safeVersion(man.Version) {
		return "", false, fmt.Errorf("插件版本 %q 里有不能用在目录名里的字符", man.Version)
	}
	if err := os.MkdirAll(m.stagingDir(), 0o755); err != nil {
		return "", false, err
	}
	stage, err := os.MkdirTemp(m.stagingDir(), man.ID+"-"+man.Version+"~")
	if err != nil {
		return "", false, err
	}
	inner, weak, err := f.fetchPackage(ctx, rel, raw, stage)
	if err != nil {
		_ = os.RemoveAll(stage)
		return "", false, err
	}
	if inner.ID != man.ID || inner.Version != man.Version {
		_ = os.RemoveAll(stage)
		return "", false, errors.New("包里的插件 id 或版本和发布里的 plugin.json 不一样")
	}
	if err := writePackageList(stage); err != nil {
		_ = os.RemoveAll(stage)
		return "", false, err
	}
	return stage, weak, nil
}

// Source 是插件的来源记录（没有时 ok=false：老的安装）。
func (m *Manager) Source(id string) (Source, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	s, ok := m.sources[id]
	return s, ok
}

// PendingUpdate 是检查到的新版本（没有时 ok=false）。
func (m *Manager) PendingUpdate(id string) (UpdateInfo, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	u, ok := m.updates.Plugins[id]
	return u, ok
}

// Blocked 是插件不满足 requires.hiro 的原因（满足为 ""）。
func (m *Manager) Blocked(id string) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.blocked[id]
}

// Backup 是能退回的上一版版本号（没有备份为 ""）。
func (m *Manager) Backup(id string) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.backups[id]
}

// CheckedAt 是上次检查更新的时间（没查过为零值）。
func (m *Manager) CheckedAt() time.Time {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.updates.CheckedAt
}

// CheckUpdates 查从 GitHub 装、没固定的插件有没有新版本（只读 Release 里那份 plugin.json）。
// force 为 false 时一天最多查一次（时间记在 updates.json）；管理插件页的「检查更新」用 force。
// 返回这次查到有新版本的插件数；某个插件查不到时原因记进 updates.json 的 errors，其余照查。
// 查不到的插件留着上次查到的新版本提示；有查不到的就不算查过（CheckedAt 不动），过 retryAfter 再查。
// 后台自动查和手动查排队（一次只查一个，免得慢的那次拿旧结果盖掉新的）；查的时候用户固定、跳过、
// 换渠道或卸载了的插件，写结果时按那一刻的来源记录过一遍，不把用户刚做的选择盖掉；换了渠道的插件
// 这次的结果和失败原因都不要，也不算查过，下一次自动检查按新渠道补查。
func (m *Manager) CheckUpdates(ctx context.Context, force bool) (int, error) {
	m.check.Lock()
	defer m.check.Unlock()
	m.mu.Lock()
	m.initLocked()
	if !force && m.throttledLocked(m.now()) {
		m.mu.Unlock()
		return 0, nil
	}
	type job struct {
		id  string
		src Source
		cur *Manifest
		ap  *Approval
	}
	var jobs []job
	channel := map[string]string{} // 插件 id → 这次按哪个渠道查的
	for id, src := range m.sources {
		cur := m.installed[id]
		if src.Type != "github" && src.Type != SourceMarket || src.Pinned || cur == nil {
			continue
		}
		j := job{id: id, src: src, cur: cur}
		if ap, ok := m.approvals[id]; ok {
			j.ap = &ap
		}
		jobs = append(jobs, j)
		channel[id] = src.Channel
	}
	appVersion, officialURL := m.AppVersion, m.OfficialURL
	m.mu.Unlock()

	f := m.fetcher()
	found := map[string]UpdateInfo{}
	errs := map[string]string{}
	var marketErr error
	if slices.ContainsFunc(jobs, func(j job) bool { return j.src.Type == SourceMarket }) {
		marketErr = m.RefreshMarket(ctx) // 市场装的插件按目录查：先刷新一次目录
	}
	for _, j := range jobs {
		if j.src.Type == SourceMarket {
			if marketErr != nil {
				errs[j.id] = marketErr.Error()
			} else if u, ok := m.marketUpdate(j.src, j.cur, j.ap, appVersion); ok {
				found[j.id] = u
			}
			continue
		}
		u, ok, err := f.check(ctx, j.src, j.cur, j.ap, appVersion)
		switch {
		case err != nil:
			errs[j.id] = err.Error()
		case ok:
			found[j.id] = u
		}
	}
	var official []Official
	if officialURL != "" {
		if b, err := f.get(ctx, officialURL, maxManifestBytes, ""); err == nil {
			official, _ = parseOfficial(b)
		}
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	// checkable 是插件此刻还该查：还装着、从 GitHub 或插件市场装、没固定（查的时候用户可能固定了、卸载了）
	checkable := func(id string) bool {
		src, ok := m.sources[id]
		return ok && m.installed[id] != nil && (src.Type == "github" || src.Type == SourceMarket) && !src.Pinned
	}
	// stale 是查的时候换了渠道的插件：这次是按旧渠道查的，结果（查到的、没查到的）都不算，
	// 也不算查过（CheckedAt 不动），下一次自动检查按新渠道补查
	stale := map[string]bool{}
	for _, j := range jobs {
		if checkable(j.id) && m.sources[j.id].Channel != channel[j.id] {
			stale[j.id] = true
		}
	}
	for id := range errs {
		if !checkable(id) || stale[id] {
			delete(errs, id)
			continue
		}
		if old, ok := m.updates.Plugins[id]; ok { // 这次没查到：上次查到的提示留着（查的时候用户跳过、固定了的已经从表里拿掉了）
			found[id] = old
		}
	}
	for id, u := range found {
		src, cur := m.sources[id], m.installed[id]
		switch {
		case !checkable(id):
		case stale[id]: // 查的时候换了渠道：这是旧渠道的结果，下次按新渠道查
		case src.Skip != "" && src.Skip == u.Version: // 查的时候跳过了这一版
		default:
			// 查的时候插件被更新了：别把已经装上的版本当新版本提示
			if c, ok := CompareVersions(u.Version, cur.Version); !ok || c > 0 {
				continue
			}
		}
		delete(found, id)
	}
	n := 0
	for id := range found {
		if _, kept := errs[id]; !kept {
			n++
		}
	}
	now := m.now().UTC()
	st := updateState{CheckedAt: now, Plugins: found}
	if len(errs) > 0 {
		st.CheckedAt, st.Errors, st.RetryAt = m.updates.CheckedAt, errs, now.Add(retryAfter)
	}
	if len(stale) > 0 { // 有插件按旧渠道查的：不算查过，下一次自动检查（后台每小时看一眼）就补查
		st.CheckedAt = m.updates.CheckedAt
		if len(errs) == 0 { // 同一轮还有别的插件被限流时，保留上面 30 分钟的退避，不立刻再查（#239 复审）
			st.RetryAt = now
		}
	}
	m.updates = st
	if official != nil {
		m.official = official
	}
	if err := m.saveUpdatesLocked(); err != nil {
		return n, fmt.Errorf("检查结果没存上：%w", err)
	}
	return n, nil
}

// throttledLocked 是自动检查这会儿该不该跳过：上次有插件没查到时到 RetryAt 再查，否则一天一次。
func (m *Manager) throttledLocked(now time.Time) bool {
	st := m.updates
	if !st.RetryAt.IsZero() {
		return now.Before(st.RetryAt)
	}
	return !st.CheckedAt.IsZero() && now.Sub(st.CheckedAt) < checkEvery
}

// CheckFailures 是上次检查有几个插件没查到。
func (m *Manager) CheckFailures() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return len(m.updates.Errors)
}

// check 查一个插件：最新的 Release 版本比装着的高、不是跳过的那版，就算有新版本。
func (f fetcher) check(ctx context.Context, src Source, cur *Manifest, ap *Approval, appVersion string) (UpdateInfo, bool, error) {
	rel, err := f.latest(ctx, src.Repo, src.Channel)
	if err != nil {
		return UpdateInfo{}, false, err
	}
	next, _, err := f.releaseManifest(ctx, rel)
	if err != nil {
		return UpdateInfo{}, false, err
	}
	if next.ID != cur.ID {
		return UpdateInfo{}, false, fmt.Errorf("仓库里的插件 id 变成了 %q", next.ID)
	}
	if c, ok := CompareVersions(next.Version, cur.Version); ok && c <= 0 || !ok && next.Version == cur.Version {
		return UpdateInfo{}, false, nil
	}
	if src.Skip != "" && src.Skip == next.Version {
		return UpdateInfo{}, false, nil
	}
	u := UpdateInfo{Version: next.Version, Tag: rel.Tag, Notes: rel.Body, URL: rel.HTMLURL, Prerelease: rel.Prerelease}
	if err := checkRequire(next.Requires.Hiro, appVersion); err != nil {
		u.Blocked = err.Error()
	}
	_, platform, _ := f.pickPackage(rel)
	diffPerms(&u, cur, ap, next, !platform) // 按平台的包里 command 和单独那份可以不同，下载前看不出来，等更新时按包里的比
	return u, true, nil
}

// StartChecks 在后台检查更新：启动 1 分钟后查一次，之后每小时看一眼、一天最多真查一次。
// wake 在查完后回到界面线程重画（可以是 nil）。Close 时停。
func (m *Manager) StartChecks(wake func()) {
	m.mu.Lock()
	if m.stop != nil {
		m.mu.Unlock()
		return
	}
	stop := make(chan struct{})
	m.stop = stop
	m.mu.Unlock()
	go func() {
		t := time.NewTimer(checkDelay)
		defer t.Stop()
		for {
			select {
			case <-stop:
				return
			case <-t.C:
			}
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
			n, _ := m.CheckUpdates(ctx, false)
			cancel()
			if n > 0 && wake != nil {
				wake()
			}
			t.Reset(time.Hour)
		}
	}()
}

// UpdatePlugin 把插件更新到检查到的最新版（插件更新设计 §6）：有局在跑时拒绝；
// 下载校验好以后停掉插件、旧目录改名成 .backup/<id>-<旧版本>、新版本换进来，换好了才删更早的备份（只留一个），
// 旧目录里插件运行时写的文件搬过去；同意记录还管得住新清单就直接启用，管不住就等重新同意。
// 任何一步失败都把旧版本放回去。
// h 用来看有没有局在跑（下载前、下载后各看一次），要在界面线程调；界面上分成 prepareUpdate（后台下载）
// 和 finishUpdate（界面线程上确认没开局，紧接着在界面线程上换目录，中间不留空）两步。
func (m *Manager) UpdatePlugin(ctx context.Context, id string, h plugin.Host) (*Manifest, error) {
	if liveJob(h) {
		return nil, ErrLiveJob
	}
	p, err := m.prepareUpdate(ctx, id, "")
	if err != nil {
		return nil, err
	}
	if liveJob(h) { // 下载的时候开了局
		m.discardUpdate(p)
		return nil, ErrLiveJob
	}
	return m.finishUpdate(p)
}

// preparedUpdate 是下载、校验好、放在 .staging 里等着换进去的新版本。
type preparedUpdate struct {
	id, stage, from string
	tag             string
	weak            bool
}

func (m *Manager) discardUpdate(p *preparedUpdate) {
	if p != nil {
		_ = os.RemoveAll(p.stage)
	}
}

// errReleaseChanged 是点「更新」时 GitHub 上的最新版已经不是用户看过说明的那一版（检查之后作者又发了新版）。
type errReleaseChanged struct{ tag string }

func (e *errReleaseChanged) Error() string {
	return fmt.Sprintf("有更新的版本出来了（%s），请先看一下它的说明再更新。", e.tag)
}

// prepareUpdate 查最新版、下载、校验、解到 .staging（不动装着的插件；不拿 op，下载慢，别让界面线程等它）。
// want 是用户看过说明的那一版的 tag（管理插件页上展示的检查结果）：最新版已经不是它时不装，返回 *errReleaseChanged；
// 为空时装此刻的最新版（UpdatePlugin 用）。
func (m *Manager) prepareUpdate(ctx context.Context, id, want string) (*preparedUpdate, error) {
	m.mu.Lock()
	m.initLocked()
	src, cur := m.sources[id], m.installed[id]
	appVersion := m.AppVersion
	m.mu.Unlock()
	if cur == nil {
		return nil, fmt.Errorf("没装 %s", id)
	}
	if src.Type == SourceMarket {
		return m.prepareMarketUpdate(ctx, id, want, cur, appVersion)
	}
	if src.Type != "github" {
		return nil, errors.New("这个插件不是从 GitHub 或插件市场装的，查不了更新")
	}
	f := m.fetcher()
	rel, err := f.latest(ctx, src.Repo, src.Channel)
	if err != nil {
		return nil, err
	}
	if want != "" && rel.Tag != want {
		return nil, &errReleaseChanged{tag: rel.Tag}
	}
	next, raw, err := f.releaseManifest(ctx, rel)
	if err != nil {
		return nil, err
	}
	if next.ID != id {
		return nil, fmt.Errorf("仓库里的插件 id 变成了 %q，不能当成更新", next.ID)
	}
	if c, ok := CompareVersions(next.Version, cur.Version); !ok || c <= 0 {
		return nil, fmt.Errorf("已经是最新版（%s）", cur.Version)
	}
	if err := checkRequire(next.Requires.Hiro, appVersion); err != nil {
		return nil, err
	}
	stage, weak, err := m.stage(ctx, f, rel, raw, next)
	if err != nil {
		return nil, err
	}
	return &preparedUpdate{id: id, stage: stage, from: cur.Version, tag: rel.Tag, weak: weak}, nil
}

// finishUpdate 把下载好的新版本换进去（插件更新设计 §6 第 3–6 步）。顺序保证任何时候中断都有路回去：
// 现在这一版先挪成备份、新版本再换进来，都成了才删更早的备份；挪走以后、换进来之前程序被关掉的，
// 下次启动时 recoverDirsLocked 把备份放回去。
func (m *Manager) finishUpdate(p *preparedUpdate) (*Manifest, error) {
	m.op.Lock()
	defer m.op.Unlock()
	id, stage := p.id, p.stage
	m.mu.Lock()
	src, cur := m.sources[id], m.installed[id]
	prev, hadPrev := m.approvals[id]
	m.mu.Unlock()
	if cur == nil || cur.Version != p.from {
		m.discardUpdate(p)
		return nil, errors.New("插件在下载的时候被换掉或卸载了，没有更新")
	}
	if !safeVersion(cur.Version) {
		m.discardUpdate(p)
		return nil, fmt.Errorf("现在这一版的版本号 %q 不能用在备份目录名里，没有更新", cur.Version)
	}
	dst := filepath.Join(m.dir(), id)
	name := id + "-" + cur.Version
	backup := filepath.Join(m.backupDir(), name)
	fail := func(err error) (*Manifest, error) {
		_ = os.RemoveAll(stage)
		m.Load()
		return nil, err
	}
	m.stopExt(id)
	if err := carryRuntime(dst, stage, readPackageList(dst), readPackageList(stage)); err != nil {
		return fail(fmt.Errorf("搬插件自己的文件时出错，没有更新：%w", err))
	}
	if err := os.MkdirAll(m.backupDir(), 0o755); err != nil {
		return fail(err)
	}
	// 和现在这一版同版本的旧备份（同一个版本装过两次才会有）内容是重复的，先删掉给新备份腾名字；更早的备份不动
	if err := os.RemoveAll(backup); err != nil {
		return fail(fmt.Errorf("旧版本没能挪去备份，没有更新：%w", err))
	}
	if err := renameDir(dst, backup); err != nil {
		return fail(fmt.Errorf("旧版本没能挪去备份，没有更新：%w", err))
	}
	if err := renameDir(stage, dst); err != nil {
		if rerr := renameDir(backup, dst); rerr != nil {
			return fail(fmt.Errorf("新版本没能换进来，旧版本也没能放回（在 .backup/%s，下次启动时自动放回）：%w", name, err))
		}
		return fail(fmt.Errorf("新版本没能换进来，已放回旧版本：%w", err))
	}
	m.mu.Lock()
	src.Release, src.Skip = p.tag, ""
	src.InstalledAt = m.now().UTC().Format(time.RFC3339)
	src.PrevApproval = nil
	if hadPrev {
		ap := prev
		src.PrevApproval = &ap
	}
	m.sources[id] = src
	err := m.saveSourcesLocked()
	if err == nil {
		delete(m.updates.Plugins, id)
		_ = m.saveUpdatesLocked()
	}
	m.mu.Unlock()
	if err != nil {
		_ = os.RemoveAll(dst)
		rerr := renameDir(backup, dst)
		m.mu.Lock()
		readJSON(m.sourcesPath(), &m.sources)
		m.mu.Unlock()
		m.Load()
		if rerr != nil {
			return nil, fmt.Errorf("来源记录没写上，新版本已撤下，旧版本却没能放回（在 .backup/%s，下次启动时自动放回）：%w（放回时：%v）", name, err, rerr)
		}
		return nil, fmt.Errorf("来源记录没写上，已放回旧版本：%w", err)
	}
	_ = m.removeBackupsExcept(id, false, name) // 换好了：只留刚挪过去的这一版（删不掉的下次更新再删）
	m.Load()
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.installed[id], nil
}

// stopExt 停掉插件进程、从注册表拿掉（换目录之前）。
func (m *Manager) stopExt(id string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if e := m.exts[id]; e != nil {
		e.Close()
		delete(m.exts, id)
	}
	m.Reg.Remove(id)
}

// Rollback 退回备份的上一版：有局在跑时拒绝；停掉插件、对调目录（运行时文件搬回去）、重新载入，
// 退回后把刚才那个新版本记成「跳过」，不再提示它。更新前的同意记录一起还原。
// 只换目录、不下载，界面上在界面线程直接调（看没开局和换目录之间不留空）。
// 现在这一版先挪成 .backup/<id>-<版本>.rollback，上一版换进来以后才删；中途程序被关掉的，下次启动时放回现在这一版。
func (m *Manager) Rollback(id string, h plugin.Host) (*Manifest, error) {
	if liveJob(h) {
		return nil, ErrLiveJob
	}
	m.op.Lock()
	defer m.op.Unlock()
	bdir, bver := m.findBackup(id)
	if bdir == "" {
		return nil, errors.New("没有可以退回的上一版")
	}
	m.mu.Lock()
	m.initLocked()
	cur := m.installed[id]
	m.mu.Unlock()
	if cur == nil {
		return nil, fmt.Errorf("没装 %s", id)
	}
	if !safeVersion(cur.Version) {
		return nil, fmt.Errorf("现在这一版的版本号 %q 不能用在目录名里，没有退回", cur.Version)
	}
	dst := filepath.Join(m.dir(), id)
	m.stopExt(id)
	if err := carryRuntime(dst, bdir, readPackageList(dst), readPackageList(bdir)); err != nil {
		m.Load()
		return nil, fmt.Errorf("搬插件自己的文件时出错，没有退回：%w", err)
	}
	asideName := id + "-" + cur.Version + ".rollback"
	aside := filepath.Join(m.backupDir(), asideName)
	_ = os.RemoveAll(aside)
	if err := renameDir(dst, aside); err != nil {
		m.Load()
		return nil, fmt.Errorf("没能挪开现在这一版，没有退回：%w", err)
	}
	if err := renameDir(bdir, dst); err != nil {
		if rerr := renameDir(aside, dst); rerr != nil {
			m.Load()
			return nil, fmt.Errorf("上一版没能换回来，现在这一版也没能放回（在 .backup/%s，下次启动时自动放回）：%w", asideName, err)
		}
		m.Load()
		return nil, fmt.Errorf("上一版没能换回来，现在这一版照旧：%w", err)
	}
	_ = os.RemoveAll(aside)
	m.mu.Lock()
	src := m.sources[id]
	src.Release, src.Skip = "v"+bver, cur.Version
	src.InstalledAt = m.now().UTC().Format(time.RFC3339)
	var apErr error
	if src.PrevApproval != nil {
		if back, err := LoadManifest(dst); err == nil && src.PrevApproval.Covers(back) {
			old, had := m.approvals[id]
			m.approvals[id] = *src.PrevApproval
			if apErr = m.saveApprovals(); apErr != nil {
				// 没写上：内存里换回原样，更新前的同意记录留在来源记录里（不丢）
				if had {
					m.approvals[id] = old
				} else {
					delete(m.approvals, id)
				}
			}
		}
	}
	if apErr == nil {
		src.PrevApproval = nil
	}
	if src.Type != "" {
		m.sources[id] = src
	}
	srcErr := m.saveSourcesLocked()
	delete(m.updates.Plugins, id)
	_ = m.saveUpdatesLocked()
	m.mu.Unlock()
	m.Load()
	m.mu.Lock()
	defer m.mu.Unlock()
	got := m.installed[id]
	if got == nil {
		return nil, fmt.Errorf("退回后读不到插件 %s 的清单", id)
	}
	if srcErr != nil {
		return got, fmt.Errorf("已退回 %s，但来源记录没写上：%w", bver, srcErr)
	}
	if apErr != nil {
		return got, fmt.Errorf("已退回 %s，但更新前的同意记录没写上，要用请在管理插件页重新同意：%w", bver, apErr)
	}
	return got, nil
}

// SetPinned 固定在当前版本（不再提示更新）或取消固定。
func (m *Manager) SetPinned(id string, pinned bool) error {
	return m.editSource(id, func(s *Source) {
		s.Pinned = pinned
		if pinned {
			delete(m.updates.Plugins, id)
		}
	})
}

// SkipVersion 跳过某个版本（不再提示它，更新的版本照样提示）。
func (m *Manager) SkipVersion(id, version string) error {
	return m.editSource(id, func(s *Source) {
		s.Skip = version
		if u, ok := m.updates.Plugins[id]; ok && u.Version == version {
			delete(m.updates.Plugins, id)
		}
	})
}

// SetChannel 换渠道：stable 只看正式版，prerelease 连预发布一起看（下次检查生效）。
func (m *Manager) SetChannel(id, channel string) error {
	if channel != ChannelPrerelease {
		channel = ChannelStable
	}
	return m.editSource(id, func(s *Source) {
		if s.Channel != channel {
			s.Channel = channel
			delete(m.updates.Plugins, id)
		}
	})
}

func (m *Manager) editSource(id string, edit func(*Source)) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.initLocked()
	s, ok := m.sources[id]
	if !ok || s.Type != "github" && s.Type != SourceMarket {
		return errors.New("这个插件不是从 GitHub 或插件市场装的")
	}
	old := s
	oldUpdates := m.updates.Plugins
	if oldUpdates != nil {
		m.updates.Plugins = map[string]UpdateInfo{}
		for k, v := range oldUpdates {
			m.updates.Plugins[k] = v
		}
	}
	edit(&s)
	m.sources[id] = s
	if err := m.saveSourcesLocked(); err != nil {
		m.sources[id] = old
		m.updates.Plugins = oldUpdates
		return err
	}
	_ = m.saveUpdatesLocked()
	return nil
}

// Official 是官方插件清单（空时管理插件页不出「官方」组）。
func (m *Manager) Official() []Official {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.official == nil {
		m.official, _ = parseOfficial(officialJSON)
	}
	return slices.Clone(m.official)
}

// osRename 是 os.Rename（测试里换成会失败的，造出换目录到一半出错、程序被关掉的情形）。
var osRename = os.Rename

// renameDir 是 os.Rename；Windows 上插件进程刚退出时文件可能还被占着（杀毒软件也会），失败了退避重试几次。
func renameDir(from, to string) error {
	err := osRename(from, to)
	if runtime.GOOS != "windows" {
		return err
	}
	for i := 0; err != nil && i < 5; i++ {
		time.Sleep(time.Duration(200*(i+1)) * time.Millisecond)
		err = osRename(from, to)
	}
	return err
}

// diffPerms 把 next 要的权限和同意过的（没同意过就和装着的清单 cur）比，填进 u：新增 / 去掉的游戏操作、新开的 AI 工具 /
// 对话上下文、换了启动命令（compareCommand 时）/ 网页面板、新增的接管和隐藏信息；同意过且有变化时 Reapprove。
func diffPerms(u *UpdateInfo, cur *Manifest, ap *Approval, next *Manifest, compareCommand bool) {
	base := approvalFor(cur)
	if ap != nil {
		base = *ap
	}
	for _, a := range next.Acts {
		if !slices.Contains(base.Acts, a) {
			u.AddActs = append(u.AddActs, a)
		}
	}
	for _, a := range base.Acts {
		if !slices.Contains(next.Acts, a) {
			u.DropActs = append(u.DropActs, a)
		}
	}
	u.NewTools = len(next.Contributes.Tools) > 0 && !base.Tools
	u.NewContext = next.Contributes.Context && !base.Context
	if !base.legacy() {
		u.NewCommand = compareCommand && !slices.Equal(base.Command, next.Command)
		u.NewWeb = !slices.Equal(base.Web, next.webPanels())
	}
	u.Advisors = advisorChanges(base, next.Contributes.Advisors, next.UsesHidden)
	// 没同意过的插件本来就要同意，不算「权限有变化」
	u.Reapprove = ap != nil && (len(u.AddActs) > 0 || len(u.DropActs) > 0 || u.NewTools || u.NewContext || u.NewCommand || u.NewWeb || len(u.Advisors) > 0)
}
