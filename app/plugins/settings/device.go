package settings

import (
	"context"
	"strings"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

type deviceTarget struct {
	Backend   string `json:"backend"`
	Serial    string `json:"serial"`
	Automatic bool   `json:"automatic"`
}

type deviceSearch struct {
	Current  deviceTarget `json:"current"`
	Backends []struct {
		ID        string `json:"id"`
		Name      string `json:"name"`
		Available bool   `json:"available"`
	} `json:"backends"`
	Devices []struct {
		Serial  string `json:"serial"`
		Name    string `json:"name"`
		State   string `json:"state"`
		Backend string `json:"backend"`
	} `json:"devices"`
	SearchError string `json:"search_error"`
}

type devicePicker struct {
	data   *deviceSearch
	draft  deviceTarget
	query  string
	busy   bool
	legacy bool
	prompt virtualDisplayPrompt
	err    string
	note   string
}

func (s *S) searchDevices(h plugin.Host) {
	if s.devices.busy {
		return
	}
	s.devices.busy, s.devices.err = true, ""
	h.Go(func() func() {
		var data deviceSearch
		err := h.Call(context.Background(), []string{"device", "list"}).Decode(&data)
		return func() {
			s.devices.busy = false
			if err != nil {
				s.devices.err = err.Error()
				return
			}
			s.devices.data, s.devices.draft = &data, data.Current
			if data.Current.Automatic {
				s.devices.draft = deviceTarget{Backend: "auto"}
			}
		}
	})
}

func (s *S) saveDevice(h plugin.Host) {
	target := s.devices.draft
	args := []string{"device", "select", "--backend", target.Backend, "--serial", target.Serial}
	s.devices.busy, s.devices.err, s.devices.note = true, "", ""
	h.Go(func() func() {
		var saved struct {
			Current deviceTarget `json:"current"`
		}
		err := h.Call(context.Background(), args).Decode(&saved)
		return func() {
			s.devices.busy = false
			if err != nil {
				s.devices.err = err.Error()
				return
			}
			s.devices.data.Current, s.devices.draft = saved.Current, saved.Current
			if saved.Current.Automatic {
				s.devices.draft = deviceTarget{Backend: "auto"}
			}
			s.devices.note = "育成设备已保存。"
			s.devMu.Lock()
			s.device, s.deviceOK, s.lastProbeOK = "设备已切换，等待检测连接", nil, nil
			s.doctor = nil
			s.devices.prompt = virtualDisplayPrompt{}
			s.probedAt = h.Now()
			s.devMu.Unlock()
		}
	})
}

func androidBackend(id string) bool {
	return id == "scrcpy" || id == "adb" || id == "mumu" || id == "leidian"
}

func (s *S) deviceSelection(c *ui.Context, h plugin.Host) {
	p := &s.devices
	if p.data == nil && !p.busy && p.err == "" {
		s.searchDevices(h)
	}
	kit.Card(c).Key("device-selection").Gap(kit.S3).Padding(kit.S4).Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			ui.Text(c, "育成设备").FontSize(kit.FLead).FontWeight(650).TextColor(kit.Ink).Grow(1)
			if kit.Secondary(c, "搜索设备").Disabled(p.busy || p.prompt.Busy).Clicked() {
				s.searchDevices(h)
			}
		})
		p.prompt.View(c, h, func() { s.Probe(h) }, func() {
			s.devMu.Lock()
			s.device = "已取消连接"
			s.devMu.Unlock()
		})
		if p.busy {
			kit.Note(c, "正在读取设备…")
		}
		if p.err != "" {
			kit.Callout(c, "device-error", kit.CalloutBad, "设备操作失败", p.err, false)
		}
		if p.data == nil {
			return
		}
		current := p.data.Current.Backend
		if p.data.Current.Automatic {
			current = "auto"
		}
		if current == "" || current == "auto" {
			current = "自动（启动设置）"
		}
		for _, backend := range p.data.Backends {
			if backend.ID == current {
				current = backend.Name
				break
			}
		}
		kit.Note(c, "当前："+current+" "+p.data.Current.Serial)
		ui.SearchField(c, &p.query).Placeholder("筛选设备名称或序列号").FillWidth()
		q := strings.ToLower(strings.TrimSpace(p.query))
		for _, device := range p.data.Devices {
			if q != "" && !strings.Contains(strings.ToLower(device.Name+" "+device.Serial), q) {
				continue
			}
			label := device.Name + " · " + device.Serial
			button := kit.RowButton(c, "device-"+device.Serial, label, device.Serial == p.draft.Serial).
				Disabled(p.busy || device.State != "device").Padding(kit.S3).Gap(kit.S3)
			if button.Children(func() {
				ui.Column(c).Grow(1).Shrink(1).Children(func() {
					ui.Text(c, device.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).Wrap()
					kit.Note(c, device.Serial)
				})
				state := map[string]string{"device": "已连接", "unauthorized": "未授权 USB 调试", "offline": "离线", "no": "无访问权限"}[device.State]
				kit.Note(c, state)
			}).Clicked() {
				p.draft.Serial = device.Serial
				if device.Backend != "" && (!androidBackend(p.draft.Backend) || (device.Backend == "mumu" && p.draft.Backend == "scrcpy")) {
					p.draft.Backend = device.Backend
				} else if !androidBackend(p.draft.Backend) {
					p.draft.Backend = "scrcpy"
				}
			}
		}
		if len(p.data.Devices) == 0 {
			kit.Note(c, "未发现 Android 设备；可连接并授权 USB 调试后重搜，或使用下面的其他后端。")
		}
		if p.data.SearchError != "" {
			kit.Note(c, p.data.SearchError)
		}
		ui.Text(c, "连接方式").FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
		showBackends := func(legacy bool) {
			ui.Row(c).Wrap().Gap(kit.S2).Children(func() {
				for _, backend := range p.data.Backends {
					if (backend.ID == "adb") != legacy {
						continue
					}
					b := kit.Secondary(c, backend.Name).Key("backend-" + backend.ID).Disabled(!backend.Available || p.busy)
					if p.draft.Backend == backend.ID {
						b = b.Background(kit.BrandT).TextColor(kit.BrandInk)
					}
					if b.Clicked() {
						p.draft.Backend = backend.ID
						if !androidBackend(backend.ID) {
							p.draft.Serial = ""
						}
					}
				}
			})
		}
		showBackends(false)
		kit.Disclosure(c, "legacy-adb", "ADB 采集（不推荐）", "速度较慢，兼容旧设备", &p.legacy, func() { showBackends(true) })
		if androidBackend(p.draft.Backend) {
			ui.TextInput(c, &p.draft.Serial).Placeholder("ADB 序列号或已配对的无线地址，例如 192.168.1.10:5555").FillWidth()
		}
		if p.draft.Backend == "scrcpy" {
			kit.Note(c, "已有游戏时建议重建；未运行时直接在虚拟屏启动。")
		}
		if p.data.Current.Backend == "scrcpy" && !p.prompt.Required {
			if kit.Primary(c, "连接游戏").Disabled(p.busy || p.prompt.Busy || s.probing || h.LiveJob() != "").Clicked() {
				s.connectDevice(h)
			}
		}

		ui.Row(c).Gap(kit.S3).Wrap().Children(func() {
			ready := p.draft.Backend != "" &&
				(p.draft.Serial != "" || p.draft.Backend == "mumu" || p.draft.Backend == "leidian" || !androidBackend(p.draft.Backend))
			if kit.Primary(c, "使用此设备").Disabled(!ready || p.busy || p.prompt.Busy || s.probing || h.LiveJob() != "" || h.Pending()).Clicked() {
				s.saveDevice(h)
			}
			if p.note != "" {
				kit.Note(c, p.note)
			}
		})
	})
}

func (s *S) connectDevice(h plugin.Host) {
	if s.devices.busy || s.devices.prompt.Busy || s.probing || h.LiveJob() != "" {
		return
	}
	s.devices.busy, s.devices.err, s.devices.note = true, "", ""
	h.Go(func() func() {
		var result struct {
			Prepared             bool   `json:"prepared"`
			ConfirmationRequired bool   `json:"confirmation_required"`
			Message              string `json:"message"`
		}
		err := h.Call(context.Background(), []string{"device", "prepare"}).Decode(&result)
		return func() {
			s.devices.busy = false
			if err != nil {
				s.devices.err = err.Error()
				return
			}
			s.devices.prompt = virtualDisplayPrompt{Required: result.ConfirmationRequired, Message: result.Message}
			if result.Prepared {
				s.devices.note = "游戏已在虚拟屏启动。"
				s.Probe(h)
			}
		}
	})
}

type virtualDisplayPrompt struct {
	Required bool   `json:"confirmation_required"`
	Message  string `json:"message"`
	Busy     bool
	Error    string
}

func (p *virtualDisplayPrompt) View(c *ui.Context, h plugin.Host, ready, cancel func()) bool {
	if !p.Required {
		return false
	}
	kit.Callout(c, "virtual-restart", kit.CalloutWarn, "建议重建游戏", p.Message, false)
	if p.Error != "" {
		kit.Note(c, p.Error)
	}
	ui.Row(c).Wrap().Gap(kit.S2).Children(func() {
		if kit.Primary(c, "重建游戏").Disabled(p.Busy).Clicked() {
			p.Busy, p.Error = true, ""
			h.Go(func() func() {
				var result struct {
					Prepared bool `json:"prepared"`
				}
				err := h.Call(context.Background(), []string{"device", "prepare", "--confirm-restart"}).Decode(&result)
				return func() {
					p.Busy = false
					if err != nil {
						p.Error = err.Error()
						return
					}
					p.Required = false
					ready()
				}
			})
		}
		if kit.Secondary(c, "取消").Disabled(p.Busy).Clicked() {
			p.Required = false
			cancel()
		}
	})
	return true
}
