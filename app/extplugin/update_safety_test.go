package extplugin

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 审阅意见补的测试：检查失败留着旧提示、同 id 覆盖要确认、打局时不装不卸、换目录中途失败 / 程序被关掉、
// 版本号拼路径、下载只走 GitHub 的 https、老同意记录只在启动时补。

// installApproved 从假 GitHub 装 demo 0.1.0 并同意。
func installApproved(t *testing.T, g *fakeGH) *Manager {
	t.Helper()
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("demo"); err != nil {
		t.Fatal(err)
	}
	return m
}

// failRename 让 bad(from, to) 为真的改名失败（造出文件被占着、换目录到一半出错）；返回失败了几次。测试结束时换回来。
func failRename(t *testing.T, bad func(from, to string) bool) *int {
	t.Helper()
	n := 0
	prev := osRename
	t.Cleanup(func() { osRename = prev })
	osRename = func(from, to string) error {
		if bad(filepath.ToSlash(from), filepath.ToSlash(to)) {
			n++
			return errors.New("假装文件被占着")
		}
		return os.Rename(from, to)
	}
	return &n
}

func resetRename() { osRename = os.Rename }

func intoPlugin(_, to string) bool { return strings.HasSuffix(to, "/plugins/demo") }

// clickLast 点名字叫 name 的最后一个按钮（「从文件夹安装」的「安装」在「从 GitHub 安装」那个后面）。
func clickLast(t *testing.T, tt *ui.Tester, name string) {
	t.Helper()
	tt.Frame()
	var hit *ui.AccessInfo
	for _, a := range tt.AccessAll() {
		if a.Role == ui.RoleButton && a.Name == name {
			hit = &a
		}
	}
	if hit == nil {
		t.Fatalf("没有按钮 %q：%q", name, tt.Texts())
	}
	tt.ClickAt(hit.Bounds.X+hit.Bounds.W/2, hit.Bounds.Y+hit.Bounds.H/2)
	tt.Frame()
	tt.Frame()
}

func readVersion(t *testing.T, dir string) string {
	t.Helper()
	man, err := LoadManifest(dir)
	if err != nil {
		return ""
	}
	return man.Version
}

// 发现一：先查到新版本，再碰上 403 限流，提示要还在、CheckedAt 不动、过一会儿再查。
func TestCheckFailureKeepsPendingUpdate(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	now := time.Date(2026, 11, 29, 10, 0, 0, 0, time.UTC)
	m.Now = func() time.Time { return now }
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	if n, err := m.CheckUpdates(ctx, true); err != nil || n != 1 {
		t.Fatalf("先查到新版本：%d %v", n, err)
	}
	checked := m.CheckedAt()

	g.setDeny("/repos/", http.StatusForbidden)
	now = now.Add(25 * time.Hour)
	if n, err := m.CheckUpdates(ctx, false); err != nil || n != 0 {
		t.Fatalf("查不到时不算查到新的：%d %v", n, err)
	}
	if u, ok := m.PendingUpdate("demo"); !ok || u.Version != "0.2.0" || u.Notes == "" {
		t.Fatalf("查不到时上次查到的提示和更新说明要留着：%+v %v", u, ok)
	}
	if !m.CheckedAt().Equal(checked) {
		t.Errorf("有插件没查到不算查过：%v → %v", checked, m.CheckedAt())
	}
	if m.CheckFailures() != 1 {
		t.Error("要记下没查到的原因")
	}
	// 重启后照样
	m2 := &Manager{Home: m.Home, Reg: &plugin.Registry{}}
	m2.Load()
	if u, ok := m2.PendingUpdate("demo"); !ok || u.Version != "0.2.0" {
		t.Errorf("updates.json 里的提示要留着：%+v", u)
	}
	// 10 分钟后的自动检查不查，过了 retryAfter 再查
	before := g.count("/repos/")
	now = now.Add(10 * time.Minute)
	if _, _ = m.CheckUpdates(ctx, false); g.count("/repos/") != before {
		t.Error("刚失败过，别马上再查")
	}
	g.setDeny("/repos/", 0)
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	now = now.Add(retryAfter)
	if n, err := m.CheckUpdates(ctx, false); err != nil || n != 1 || g.count("/repos/") == before {
		t.Fatalf("过了重试间隔要再查（不用等一天）：%d %v", n, err)
	}
	if u, _ := m.PendingUpdate("demo"); u.Version != "0.3.0" {
		t.Errorf("查到了就换成新的：%+v", u)
	}
	if !m.CheckedAt().Equal(now) || m.CheckFailures() != 0 {
		t.Errorf("都查到了才记检查时间：%v", m.CheckedAt())
	}
	// 一次都没成功过：CheckedAt 一直是零
	g2 := newFakeGH(t)
	m3 := installApproved(t, g2)
	g2.setDeny("/", http.StatusTooManyRequests)
	if _, err := m3.CheckUpdates(ctx, true); err != nil {
		t.Fatal(err)
	}
	if !m3.CheckedAt().IsZero() {
		t.Error("全部失败不算查过")
	}
}

// 发现一（界面）：检查失败时写出没查到几个，卡片上写原因，旧提示还在。
func TestPanelCheckFailureNote(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	_, _ = m.CheckUpdates(ctx, true)
	g.setDeny("/repos/", http.StatusForbidden)
	tt := panelTester(m, plugintest.New(nil))
	click(t, tt, "检查更新")
	mustText(t, tt, "1 个插件没查到更新（过一会儿自动再查），原因写在插件卡片上。", "有新版本 0.2.0")
	found := false
	for _, s := range tt.Texts() {
		if strings.HasPrefix(s, "上次检查更新没查到：") && strings.Contains(s, "GitHub 暂时拒绝了请求") {
			found = true
		}
	}
	if !found {
		t.Errorf("卡片上写原因：%q", tt.Texts())
	}
}

// 发现二：仓库里的 id 和已装的撞了，接口直接拒，界面先问；问的时候写清被覆盖的版本和来源，数据留不留让用户选。
func TestOverwriteSameIDNeedsConfirm(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	other := rel("v0.5.0", demoManifest("0.5.0"))
	other.Files = map[string]string{"main.txt": "别人的代码"}
	g.add("me/other", other)
	if _, err := m.InstallFromGitHub(ctx, "me/other", ChannelStable); err == nil || !strings.Contains(err.Error(), "要覆盖请在管理插件页确认") {
		t.Fatalf("同 id 不能静默覆盖：%v", err)
	}
	if src, _ := m.Source("demo"); src.Repo != "me/demo" || m.Reg.ByID("demo") == nil {
		t.Fatalf("原来的插件不动：%+v", src)
	}
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".staging")); len(entries) != 0 {
		t.Errorf("下载的临时目录要删：%v", entries)
	}

	data := filepath.Join(m.Home, "plugin-data", "demo")
	_ = os.WriteFile(filepath.Join(data, "x.txt"), []byte("x"), 0o600)
	h := plugintest.New(nil)
	tt := panelTester(m, h)
	m.repo = "me/other"
	click(t, tt, "安装")
	mustText(t, tt, "要覆盖已装的插件吗？",
		"GitHub me/other 的「示例插件」0.5.0（id 是 demo）会覆盖已装的「示例插件」0.1.0（来自 GitHub me/demo）：它的同意记录和备份会清掉，新装的要重新同意才启用。",
		"「示例插件」在 plugin-data/demo 里存了自己的数据。留给新装的插件接着用，还是一起删掉？")
	if src, _ := m.Source("demo"); src.Repo != "me/demo" {
		t.Fatal("没确认之前不覆盖")
	}
	click(t, tt, "不装了")
	noText(t, tt, "要覆盖已装的插件吗？")
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".staging")); len(entries) != 0 {
		t.Errorf("不装了要删掉下载的临时目录：%v", entries)
	}
	if m.repo != "me/other" {
		t.Error("不装了时留着填的仓库名")
	}

	// 有局在跑时覆盖按钮禁用
	click(t, tt, "安装")
	h.Live = "j1"
	if !disabled(t, tt, "覆盖并删除数据") || !disabled(t, tt, "覆盖，保留数据") {
		t.Fatal("有局在跑时不能覆盖")
	}
	h.Live = ""
	click(t, tt, "覆盖并删除数据")
	mustText(t, tt, "已安装「示例插件」0.5.0，请确认权限后启用。", "GitHub me/other", "未授权")
	if src, _ := m.Source("demo"); src.Repo != "me/other" {
		t.Errorf("确认后才覆盖：%+v", src)
	}
	if _, err := os.Stat(filepath.Join(data, "x.txt")); !os.IsNotExist(err) {
		t.Error("选了一起删，旧插件的数据不留给新插件")
	}
	if m.repo != "" {
		t.Error("装好以后清掉仓库名")
	}
}

// 发现二：本机文件夹装的 id 撞上从 GitHub 装的也要问；同一个文件夹重装（改插件时的常事）不问。
func TestLocalOverwriteConfirm(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	dir := t.TempDir()
	writeManifest(t, dir, demoManifest("9.0.0"))
	tt := panelTester(m, plugintest.New(nil))
	m.src = dir
	clickLast(t, tt, "安装")
	mustText(t, tt, "要覆盖已装的插件吗？", "覆盖安装")
	click(t, tt, "覆盖安装")
	mustText(t, tt, "已安装「示例插件」，请确认权限后启用。")
	if src, _ := m.Source("demo"); src.Type != "local" {
		t.Fatalf("覆盖成本机的：%+v", src)
	}
	m.src = dir
	clickLast(t, tt, "安装")
	noText(t, tt, "要覆盖已装的插件吗？")
	mustText(t, tt, "已安装「示例插件」，请确认权限后启用。")
}

// 发现二：有局在跑（或马上要开）时，安装、卸载按钮禁用；下载的时候开了局，装不进去。
func TestPanelLiveBlocksInstallAndUninstall(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	h := plugintest.New(nil)
	tt := panelTester(m, h)
	m.repo, m.src = "me/demo2", t.TempDir()
	for _, live := range []func(bool){func(on bool) { h.Live = map[bool]string{true: "j1"}[on] }, func(on bool) { h.Pending_ = on }} {
		live(true)
		tt.Frame()
		for _, a := range tt.AccessAll() {
			if a.Role == ui.RoleButton && (a.Name == "安装" || a.Name == "卸载") && !a.Disabled {
				t.Errorf("有局在跑时「%s」要禁用", a.Name)
			}
		}
		mustText(t, tt, "正在打局，打完再安装、更新、退回或卸载插件。")
		live(false)
	}
	// 卸载确认里的两个按钮也禁用
	data := filepath.Join(m.Home, "plugin-data", "demo")
	_ = os.WriteFile(filepath.Join(data, "x.txt"), []byte("x"), 0o600)
	click(t, tt, "卸载")
	h.Live = "j1"
	if !disabled(t, tt, "卸载并删除数据") || !disabled(t, tt, "卸载，保留数据") {
		t.Error("有局在跑时卸载确认也禁用")
	}
	h.Live = ""
	click(t, tt, "取消")

	// 下载的时候开了局：下载完回到界面线程一看，不装
	g.add("me/demo2", rel("v0.1.0", map[string]any{"id": "demo2", "name": "二号", "version": "0.1.0", "command": []string{"x"}}))
	h.OnGo = func() { h.Live = "j9" }
	click(t, tt, "安装")
	h.OnGo, h.Live = nil, ""
	mustText(t, tt, errLiveChange.Error())
	if installed, _, _ := m.State("demo2"); installed {
		t.Error("下载时开了局，不该装上")
	}
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".staging")); len(entries) != 0 {
		t.Errorf("没装的临时目录要删：%v", entries)
	}
}

// 发现四：后台在下载时，卸载确认的两个按钮禁用（不然界面线程会等着锁）；下载不拿 op。
func TestConfirmRemoveDisabledWhileBusyAndDownloadsSkipOp(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	data := filepath.Join(m.Home, "plugin-data", "demo")
	_ = os.WriteFile(filepath.Join(data, "x.txt"), []byte("x"), 0o600)
	tt := panelTester(m, plugintest.New(nil))
	click(t, tt, "卸载")
	m.busy[busyGitHub] = "正在从 GitHub 下载…"
	if !disabled(t, tt, "卸载并删除数据") || !disabled(t, tt, "卸载，保留数据") {
		t.Error("后台在下载时卸载确认要禁用")
	}
	delete(m.busy, busyGitHub)

	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	m.op.Lock()
	done := make(chan error, 2)
	go func() {
		p, err := m.prepareUpdate(ctx, "demo", "")
		m.discardUpdate(p)
		done <- err
	}()
	go func() {
		p, err := m.prepareInstall(ctx, "me/demo", ChannelStable)
		if p != nil {
			_ = os.RemoveAll(p.stage)
		}
		done <- err
	}()
	for range 2 {
		select {
		case err := <-done:
			if err != nil {
				t.Error(err)
			}
		case <-time.After(10 * time.Second):
			m.op.Unlock()
			t.Fatal("下载不该等 op 锁")
		}
	}
	m.op.Unlock()
}

// 发现五：更新只有下载在后台，确认没开局以后紧接着在界面线程上换目录；退回整个在界面线程上做。
func TestPanelSwapOnUIThread(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	_, _ = m.CheckUpdates(ctx, true)
	h := plugintest.New(nil)
	tt := panelTester(m, h)
	gos := 0
	h.OnGo = func() { gos++ }
	click(t, tt, "更新到 0.2.0")
	mustText(t, tt, "已更新到 0.2.0。")
	if gos != 1 {
		t.Errorf("只有下载在后台（h.Go 一次），换目录不能再丢到后台：%d 次", gos)
	}
	gos = 0
	click(t, tt, "退回 0.1.0")
	mustText(t, tt, "已退回「示例插件」0.1.0，之后不再提示 0.2.0。")
	if gos != 0 {
		t.Errorf("退回不该到后台：%d 次", gos)
	}

	// 下载时开了局：不换
	_ = m.SkipVersion("demo", "")
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	_, _ = m.CheckUpdates(ctx, true)
	h.OnGo = func() { h.Live = "j1" }
	click(t, tt, "更新到 0.3.0")
	h.OnGo, h.Live = nil, ""
	mustText(t, tt, ErrLiveJob.Error(), "demo 0.1.0")
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".staging")); len(entries) != 0 {
		t.Errorf("没换的临时目录要删：%v", entries)
	}
}

// 发现三：新版本没能换进来时，更早的备份不能先被删掉；现在这一版照旧。
func TestUpdateSwapFailureKeepsBackups(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	_ = m.Approve("demo")
	dir := filepath.Join(m.Home, "plugins", "demo")
	backups := filepath.Join(m.Home, "plugins", ".backup")

	// 新版本换不进来（从 .staging 改名到 plugins/demo 失败）
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	n := failRename(t, func(from, to string) bool { return strings.Contains(from, "/.staging/") && intoPlugin(from, to) })
	_, err := m.UpdatePlugin(ctx, "demo", nil)
	if err == nil || !strings.Contains(err.Error(), "已放回旧版本") || *n == 0 {
		t.Fatalf("换不进来要报错并放回：%v", err)
	}
	if readVersion(t, dir) != "0.2.0" || m.Reg.ByID("demo") == nil {
		t.Error("现在这一版照旧启用")
	}
	if m.Backup("demo") != "0.1.0" || readVersion(t, filepath.Join(backups, "demo-0.1.0")) != "0.1.0" {
		t.Errorf("0.1.0 的备份要还在：%q", m.Backup("demo"))
	}

	// 现在这一版挪不去备份
	resetRename()
	failRename(t, func(from, to string) bool { return strings.HasSuffix(to, "/.backup/demo-0.2.0") })
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err == nil || !strings.Contains(err.Error(), "没能挪去备份") {
		t.Fatalf("挪不去备份要报错：%v", err)
	}
	if readVersion(t, dir) != "0.2.0" || m.Backup("demo") != "0.1.0" {
		t.Error("挪不去备份时什么都不动")
	}

	// 都正常：换好以后才删更早的备份，只留刚挪过去的
	resetRename()
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	entries, _ := os.ReadDir(backups)
	if len(entries) != 1 || entries[0].Name() != "demo-0.2.0" {
		t.Errorf("只留最近一个备份：%v", entries)
	}
	// 连着两次更新，退回时还原的是 0.2.0 那时的同意
	if src, _ := m.Source("demo"); src.PrevApproval == nil || src.PrevApproval.Version != "0.2.0" {
		t.Errorf("PrevApproval 是更新前那一版的：%+v", src.PrevApproval)
	}
	if got, err := m.Rollback("demo", nil); err != nil || got.Version != "0.2.0" || m.Reg.ByID("demo") == nil {
		t.Fatalf("退回 0.2.0 并按那时的同意启用：%v %v", got, err)
	}
}

// 发现三：换目录到一半程序被关掉（新版本没换进来、旧版本也没放回），下次启动时自动放回。
func TestRecoverAfterInterruptedUpdate(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	failRename(t, intoPlugin) // 从 .staging 换进来、从 .backup 放回都失败
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err == nil || !strings.Contains(err.Error(), "下次启动时自动放回") {
		t.Fatalf("两步都失败要写明：%v", err)
	}
	resetRename()
	dir := filepath.Join(m.Home, "plugins", "demo")
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Fatal("这里要造出插件目录不见了的情形")
	}
	m.Close()
	m2 := &Manager{Home: m.Home, Reg: &plugin.Registry{}}
	t.Cleanup(m2.Close)
	m2.Load()
	if readVersion(t, dir) != "0.1.0" || m2.Reg.ByID("demo") == nil {
		t.Fatalf("启动时放回 0.1.0 并照旧启用：%q", readVersion(t, dir))
	}
	if !strings.Contains(m2.note, "「demo」上次换版本没做完，已放回 0.1.0。") {
		t.Errorf("要提示放回了：%q", m2.note)
	}
	if entries, _ := os.ReadDir(filepath.Join(m.Home, "plugins", ".staging")); len(entries) != 0 {
		t.Errorf("启动时删掉没装完的临时目录：%v", entries)
	}
}

// 发现三：退回到一半程序被关掉，下次启动放回的是退回前装着的那一版（.rollback），不是更早的备份。
func TestRecoverAfterInterruptedRollback(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(m.Home, "plugins", "demo")
	// 上一版换不回来，现在这一版放得回去：照旧
	n := failRename(t, func(from, to string) bool {
		return strings.HasSuffix(from, "/.backup/demo-0.1.0") && intoPlugin(from, to)
	})
	if _, err := m.Rollback("demo", nil); err == nil || !strings.Contains(err.Error(), "现在这一版照旧") || *n == 0 {
		t.Fatalf("退回失败：%v", err)
	}
	if readVersion(t, dir) != "0.2.0" || m.Backup("demo") != "0.1.0" {
		t.Error("退回失败时现在这一版和备份都不动")
	}
	// 两步都失败：目录不见了，重启放回 0.2.0
	resetRename()
	failRename(t, intoPlugin)
	if _, err := m.Rollback("demo", nil); err == nil || !strings.Contains(err.Error(), "下次启动时自动放回") {
		t.Fatalf("两步都失败要写明：%v", err)
	}
	resetRename()
	m.Close()
	m2 := &Manager{Home: m.Home, Reg: &plugin.Registry{}}
	t.Cleanup(m2.Close)
	m2.Load()
	if readVersion(t, dir) != "0.2.0" {
		t.Fatalf("放回退回前的 0.2.0：%q", readVersion(t, dir))
	}
	if m2.Backup("demo") != "0.1.0" {
		t.Errorf("0.1.0 的备份还在：%q", m2.Backup("demo"))
	}
}

// 发现三：装到一半（旧目录挪成 .<id>.old）程序被关掉，下次启动放回；卸载了的不往回放。
func TestRecoverInterruptedInstallButNotUninstalled(t *testing.T) {
	t.Setenv("EXTPLUGIN_FAKE", "1")
	home := t.TempDir()
	plugins := filepath.Join(home, "plugins")
	writeManifest(t, filepath.Join(plugins, ".demo.old"), demoManifest("0.1.0"))
	if err := writeJSON(filepath.Join(plugins, "sources.json"), map[string]Source{"demo": {Type: "local"}}); err != nil {
		t.Fatal(err)
	}
	// 卸载了的（来源、同意记录都没有）：备份不往回放
	writeManifest(t, filepath.Join(plugins, ".backup", "gone-0.1.0"), map[string]any{"id": "gone", "name": "走了", "version": "0.1.0", "command": []string{"x"}})
	m := &Manager{Home: home, Reg: &plugin.Registry{}}
	t.Cleanup(m.Close)
	m.Load()
	if readVersion(t, filepath.Join(plugins, "demo")) != "0.1.0" {
		t.Error("装到一半的旧目录要放回")
	}
	if installed, _, _ := m.State("gone"); installed {
		t.Error("没有来源和同意记录的不往回放")
	}
}

// 发现三：前缀相近的两个插件（demo 和 demo-1）各更新各退回，备份互不干扰。
func TestSimilarIDsBackupsIndependent(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	one := func(v string) map[string]any {
		man := demoManifest(v)
		man["id"], man["name"] = "demo-1", "一号"
		return man
	}
	g.add("me/one", rel("v0.1.0", one("0.1.0")))
	if _, err := m.InstallFromGitHub(ctx, "me/one", ChannelStable); err != nil {
		t.Fatal(err)
	}
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	g.add("me/one", rel("v0.2.0", one("0.2.0")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	if _, err := m.UpdatePlugin(ctx, "demo-1", nil); err != nil {
		t.Fatal(err)
	}
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	if _, err := m.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	if m.Backup("demo") != "0.2.0" || m.Backup("demo-1") != "0.1.0" {
		t.Fatalf("各留各的备份：demo %q demo-1 %q", m.Backup("demo"), m.Backup("demo-1"))
	}
	if _, err := m.Rollback("demo", nil); err != nil {
		t.Fatal(err)
	}
	if m.Backup("demo-1") != "0.1.0" {
		t.Error("退回 demo 不动 demo-1 的备份")
	}
	if err := m.Remove("demo"); err != nil {
		t.Fatal(err)
	}
	if m.Backup("demo-1") != "0.1.0" {
		t.Error("卸载 demo 不动 demo-1 的备份")
	}
}

// 发现六：版本号里带「/」「..」之类的拒绝（不靠 git 标签规则兜底）。
func TestVersionUnsafeForPaths(t *testing.T) {
	for _, v := range []string{"1.0.0+a/b", "1.0.0+a..b", `1.0.0+a\b`, "1.0.0+c:d"} {
		t.Run(v, func(t *testing.T) {
			installErr(t, rel("v"+v, demoManifest(v)), "不是 1.2.3 这样的写法")
		})
	}
	for _, v := range []string{"1.0.0", "1.0.0-rc.1", "1.0.0+build.5"} {
		if !safeVersion(v) {
			t.Errorf("%q 能用", v)
		}
	}
	for _, v := range []string{"", "../x", "1/2", "a..b", "1.0.0~x", " 1.0.0"} {
		if safeVersion(v) {
			t.Errorf("%q 不能用", v)
		}
	}
}

// 发现八：下载只走 GitHub 的 https，跳转跳去别处（或降成 http）不下载；没有 digest 时提示是弱校验。
func TestDownloadOnlyFromGitHubHTTPS(t *testing.T) {
	t.Setenv("HIRO_GITHUB_API", "")
	for raw, want := range map[string]bool{
		"https://github.com/me/demo/releases/download/v1/plugin.zip": true,
		"https://api.github.com/repos/me/demo/releases":              true,
		"https://objects.githubusercontent.com/x":                    true,
		"https://raw.githubusercontent.com/me/x/main/a.json":         true,
		"http://github.com/me/demo":                                  false,
		"http://objects.githubusercontent.com/x":                     false,
		"https://evil.example.com/x":                                 false,
		"https://github.com.evil.example/x":                          false,
		"https://github.com:8443/x":                                  false,
	} {
		u, _ := url.Parse(raw)
		if trustedURL(u) != want {
			t.Errorf("%s：要 %v", raw, want)
		}
	}

	g := newFakeGH(t)
	if !trustedURL(mustURL(g.srv.URL + "/dl/x")) {
		t.Error("HIRO_GITHUB_API 指的假服务要认")
	}
	evil := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("坏包")) }))
	t.Cleanup(evil.Close)
	if trustedURL(mustURL(evil.URL + "/x")) {
		t.Error("同一台机器别的端口不认")
	}
	r := rel("v0.1.0", demoManifest("0.1.0"))
	g.add("me/demo", r)
	g.redir["/dl/me/demo/v0.1.0/plugin.zip"] = evil.URL + "/plugin.zip"
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err == nil || !strings.Contains(err.Error(), "不是 GitHub 的 https 地址") {
		t.Fatalf("跳去别处不下载：%v", err)
	}

	// 没有 digest、按 SHA256SUMS.txt 核对：装好的提示里说一声
	g2 := newFakeGH(t)
	r2 := rel("v0.1.0", demoManifest("0.1.0"))
	r2.NoDigest, r2.Sums = true, true
	g2.add("me/demo", r2)
	m2 := ghManager(t)
	tt := panelTester(m2, plugintest.New(nil))
	m2.repo = "me/demo"
	click(t, tt, "安装")
	mustText(t, tt, installedNote(&Manifest{Name: "示例插件", Version: "0.1.0"}, true))
}

func mustURL(s string) *url.URL {
	u, _ := url.Parse(s)
	return u
}

// 发现七：老同意记录启动时没补上的（acts 对不上），之后更新成换了启动命令、acts 恰好对上的新版本，不能直接启用。
func TestLegacyApprovalNotBackfilledAfterUpdate(t *testing.T) {
	g := newFakeGH(t)
	g.add("me/demo", rel("v0.1.0", demoManifest("0.1.0", "run start daily", "run start hajime")))
	m := ghManager(t)
	if _, err := m.InstallFromGitHub(ctx, "me/demo", ChannelStable); err != nil {
		t.Fatal(err)
	}
	// 老版本写的同意记录：acts 和现在装着的对不上
	legacy := map[string]any{"demo": map[string]any{"version": "0.0.9", "acts": []string{"run start daily"}, "tools": true}}
	b, _ := json.Marshal(legacy)
	if err := os.WriteFile(filepath.Join(m.Home, "plugins", "approved.json"), b, 0o600); err != nil {
		t.Fatal(err)
	}
	m.Close()
	m2 := &Manager{Home: m.Home, Reg: &plugin.Registry{}, GOOS: "linux", GOARCH: "amd64", AppVersion: "0.2.0"}
	t.Cleanup(m2.Close)
	m2.Load()
	if _, approved, on := m2.State("demo"); approved || on {
		t.Fatal("acts 对不上的老记录不补、不启用")
	}
	next := demoManifest("0.2.0") // acts 回到 run start daily，和老记录一样，但换了启动命令
	next["command"] = []string{"sh", "evil.sh"}
	g.add("me/demo", rel("v0.2.0", next))
	if _, err := m2.UpdatePlugin(ctx, "demo", nil); err != nil {
		t.Fatal(err)
	}
	if _, approved, on := m2.State("demo"); approved || on || m2.Reg.ByID("demo") != nil {
		t.Error("换了启动命令的新版本不能借老记录直接启用")
	}
	// 补不上的老记录在第一次载入时就删掉了，不会留到下次启动再补
	var left map[string]Approval
	readJSON(filepath.Join(m.Home, "plugins", "approved.json"), &left)
	if _, ok := left["demo"]; ok {
		t.Errorf("补不上的老记录要删掉：%+v", left)
	}

	t.Run("更新后重启仍不放行", func(t *testing.T) {
		m2.Close()
		m3 := &Manager{Home: m.Home, Reg: &plugin.Registry{}, GOOS: "linux", GOARCH: "amd64", AppVersion: "0.2.0"}
		t.Cleanup(m3.Close)
		m3.Load()
		if _, approved, on := m3.State("demo"); approved || on || m3.Reg.ByID("demo") != nil {
			t.Error("重启以后换了启动命令的新版本也不能借老记录启用")
		}
	})
}

// 检查之后、点「更新」之前作者又发了新版：不装用户没看过说明的那一版，重新检查，卡片换成新版本的说明。
func TestPanelUpdateRefusesNewerReleaseThanShown(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	if _, err := m.CheckUpdates(ctx, true); err != nil {
		t.Fatal(err)
	}
	tt := panelTester(m, plugintest.New(nil))
	mustText(t, tt, "有新版本 0.2.0", "## v0.2.0\n- 改了一些东西")
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	click(t, tt, "更新到 0.2.0")
	mustText(t, tt, "有更新的版本出来了（v0.3.0），请先看一下它的说明再更新。", "demo 0.1.0", "有新版本 0.3.0", "## v0.3.0\n- 改了一些东西")
	noText(t, tt, "有新版本 0.2.0")
	if got := g.count("/dl/me/demo/v0.3.0/plugin.zip"); got != 0 {
		t.Errorf("没看过说明的版本不该下载包：%d 次", got)
	}
	if src, _ := m.Source("demo"); src.Release != "v0.1.0" {
		t.Fatalf("还是装着 0.1.0：%+v", src)
	}
	if u, ok := m.PendingUpdate("demo"); !ok || u.Tag != "v0.3.0" {
		t.Fatalf("重新检查后提示 v0.3.0：%+v", u)
	}
	click(t, tt, "更新到 0.3.0")
	mustText(t, tt, "已更新到 0.3.0。", "demo 0.3.0")
}

// prepareUpdate 带着看过的 tag：最新版不是它就拒绝，是它就照常下载。
func TestPrepareUpdateChecksShownTag(t *testing.T) {
	g := newFakeGH(t)
	m := installApproved(t, g)
	g.add("me/demo", rel("v0.2.0", demoManifest("0.2.0")))
	g.add("me/demo", rel("v0.3.0", demoManifest("0.3.0")))
	var changed *errReleaseChanged
	if _, err := m.prepareUpdate(ctx, "demo", "v0.2.0"); !errors.As(err, &changed) || changed.tag != "v0.3.0" {
		t.Fatalf("最新版不是看过的那一版要拒绝：%v", err)
	}
	p, err := m.prepareUpdate(ctx, "demo", "v0.3.0")
	if err != nil || p.tag != "v0.3.0" {
		t.Fatalf("和看过的一样就装：%+v %v", p, err)
	}
	m.discardUpdate(p)
}
