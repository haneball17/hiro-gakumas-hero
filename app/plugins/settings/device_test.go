package settings

import (
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

const deviceInventoryJSON = `{"current":{"backend":"dmm","serial":""},"backends":[{"id":"scrcpy","name":"Android · scrcpy 虚拟屏","available":true},{"id":"adb","name":"Android · ADB 主屏","available":true},{"id":"mumu","name":"MuMu 模拟器","available":true},{"id":"leidian","name":"雷电模拟器","available":true},{"id":"dmm","name":"Windows · DMM","available":true},{"id":"maatools","name":"Mac · PlayCover MaaTools","available":false}],"devices":[{"serial":"PHONE","name":"小米 14","state":"device"},{"serial":"TABLET","name":"三星平板","state":"unauthorized"},{"serial":"OFFLINE","name":"旧设备","state":"offline"}]}`

func TestSelectDiscoveredDevicePersistsExplicitSerial(t *testing.T) {
	h := plugintest.New(map[string]string{"device list": deviceInventoryJSON, "device select": `{"current":{"backend":"scrcpy","serial":"PHONE"}}`, "device prepare": `{"confirmation_required":true,"message":"检测到已有游戏，建议在虚拟屏重建游戏。"}`})
	s := &S{}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.deviceSelection(c, h) }), 960, 1000)
	if !tt.HasText("未授权 USB 调试") || !tt.HasText("离线") {
		t.Fatal(tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "小米 14 · PHONE"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if s.devices.draft.Backend != "scrcpy" || s.devices.draft.Serial != "PHONE" {
		t.Fatal(s.devices.draft)
	}
	if err := plugintest.ClickButton(tt, "使用此设备"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !h.Called("device select --backend scrcpy --serial PHONE") {
		t.Fatal(h.Calls)
	}
	if h.Called("device prepare") || tt.HasText("建议重建游戏") {
		t.Fatal("保存设备不应启动或重建游戏", h.Calls)
	}
	if err := plugintest.ClickButton(tt, "连接游戏"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !h.Called("device prepare") || !tt.HasText("建议重建游戏") {
		t.Fatal(tt.Texts(), h.Calls)
	}
}

func TestDevicePickerDisablesUnauthorizedUnsupportedAndLiveSwitch(t *testing.T) {
	h := plugintest.New(map[string]string{"device list": deviceInventoryJSON})
	s := &S{}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.deviceSelection(c, h) }), 520, 1200)
	for _, label := range []string{"三星平板 · TABLET", "Mac · PlayCover MaaTools"} {
		button, ok := tt.AccessByRole(ui.RoleButton, label)
		if !ok || !button.Disabled {
			t.Fatalf("%s must be disabled: %+v", label, button)
		}
	}
	s.devices.query = "PHONE"
	tt.Frame()
	if strings.Contains(strings.Join(tt.Texts(), " "), "三星平板") {
		t.Fatal("search did not filter devices")
	}
	h.Live = "active-job"
	tt.Frame()
	button, _ := tt.AccessByRole(ui.RoleButton, "使用此设备")
	if !button.Disabled {
		t.Fatal("must not switch a live task's device")
	}
}

func TestDevicePickerSavesAutomaticSelection(t *testing.T) {
	inventory := strings.Replace(deviceInventoryJSON, `"backends":[`, `"backends":[{"id":"auto","name":"自动（沿用启动设置）","available":true},`, 1)
	h := plugintest.New(map[string]string{"device list": inventory, "device select": `{"current":{"backend":"mumu","automatic":true}}`})
	s := &S{}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.deviceSelection(c, h) }), 960, 1000)
	for _, label := range []string{"自动（沿用启动设置）", "使用此设备"} {
		if err := plugintest.ClickButton(tt, label); err != nil {
			t.Fatal(err)
		}
		tt.Frame()
	}
	if !h.Called("device select --backend auto --serial ") || s.devices.draft.Backend != "auto" || !s.devices.data.Current.Automatic {
		t.Fatal(h.Calls, s.devices.draft)
	}
}

func TestOnlyLegacyADBIsCollapsedByDefault(t *testing.T) {
	h := plugintest.New(map[string]string{"device list": deviceInventoryJSON})
	s := &S{}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.deviceSelection(c, h) }), 960, 1000)
	for _, label := range []string{"MuMu 模拟器", "雷电模拟器"} {
		if _, ok := tt.AccessByRole(ui.RoleButton, label); !ok {
			t.Fatalf("%s must remain visible", label)
		}
	}
	if _, ok := tt.AccessByRole(ui.RoleButton, "Android · ADB 主屏"); ok {
		t.Fatal("legacy ADB should be collapsed")
	}
	if err := plugintest.ClickButton(tt, "ADB 采集（不推荐） · 速度较慢，兼容旧设备"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if _, ok := tt.AccessByRole(ui.RoleButton, "Android · ADB 主屏"); !ok {
		t.Fatal("legacy option missing after expanding")
	}
}

func TestExistingGamePromptWaitsForUserConfirmation(t *testing.T) {
	h := plugintest.New(map[string]string{
		"device list":                      deviceInventoryJSON,
		"device prepare":                   `{"confirmation_required":true,"message":"检测到已有游戏，建议在虚拟屏重建游戏。"}`,
		"device prepare --confirm-restart": `{"prepared":true}`,
		"doctor":                           `{"items":[{"id":"platform","ok":true,"detail":"Android · scrcpy：已连接"}]}`,
	})
	s := &S{}
	s.connectDevice(h)
	if !s.devices.prompt.Required || h.Called("device prepare --confirm-restart") {
		t.Fatal("must ask before rebuilding")
	}
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.deviceSelection(c, h) }), 960, 1200)
	if err := plugintest.ClickButton(tt, "取消"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if h.Called("device prepare --confirm-restart") {
		t.Fatal("cancel rebuilt game")
	}
	s.connectDevice(h)
	tt.Frame()
	if err := plugintest.ClickButton(tt, "重建游戏"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !h.Called("device prepare --confirm-restart") {
		t.Fatal(h.Calls)
	}
	if !s.deviceConnected() {
		t.Fatal("confirmed startup did not run read-only probe")
	}
}

func TestWizardConnectDoesNotSkipDeviceSelectionWhenDMMConnected(t *testing.T) {
	mumuInventory := `{"current":{"backend":"auto","serial":"","automatic":true},"backends":[{"id":"auto","name":"自动（沿用启动设置）","available":true},{"id":"scrcpy","name":"Android · scrcpy 虚拟屏（推荐）","available":true},{"id":"mumu","name":"MuMu 模拟器","available":true},{"id":"dmm","name":"Windows · DMM","available":true}],"devices":[{"serial":"127.0.0.1:16384","name":"MuMu 实例 0（MuMu模拟器12）","state":"device","backend":"mumu"},{"serial":"127.0.0.1:16448","name":"MuMu 实例 2（学マス小号）","state":"device","backend":"mumu"}]}`
	f := &fake{secrets: map[string]string{}, ready: true}
	h := plugintest.New(map[string]string{
		"doctor":         `{"items":[]}`,
		"doctor --probe": `{"items":[{"id":"platform","ok":true,"detail":"Windows · DMM 版：已连接，画面 720×1280"}]}`,
		"device list":    mumuInventory,
		"device select":  `{"current":{"backend":"mumu","serial":"127.0.0.1:16448","automatic":false}}`,
	})
	s, tt := wizardAt(t, f, h, 1)
	tt.Frame()
	if s.step != 1 {
		t.Fatalf("连上 DMM 后向导不应自动跳过设备选择：step=%d", s.step)
	}
	if err := plugintest.ClickButton(tt, "MuMu 实例 2（学マス小号） · 127.0.0.1:16448"); err != nil {
		t.Fatalf("应展示带实例号的 MuMu 条目：%v %q", err, tt.Texts())
	}
	tt.Frame()
	if s.devices.draft.Backend != "mumu" || s.devices.draft.Serial != "127.0.0.1:16448" {
		t.Fatalf("点击 MuMu 条目应自动切到 mumu 后端：%+v", s.devices.draft)
	}
	if err := plugintest.ClickButton(tt, "使用此设备"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !h.Called("device select --backend mumu --serial 127.0.0.1:16448") {
		t.Fatalf("保存 MuMu 实例失败：%v", h.Calls)
	}
}
