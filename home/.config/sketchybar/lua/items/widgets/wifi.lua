local colors = require("lua.colors")
local icons = require("lua.icons")
local settings = require("lua.settings")

local popup_width = 250

-- WiFi widget (yellow border)
local wifi = sbar.add("item", "widgets.wifi", {
	position = "right",
	update_freq = 10,
	icon = {
		string = icons.wifi.disconnected,
		color = colors.yellow,
		padding_left = 12,
		padding_right = 4,
		font = { family = settings.font.text, style = settings.font.style_map["Regular"], size = 17.0 },
	},
	label = {
		string = "Off",
		color = colors.white,
		padding_right = 12,
		font = { family = settings.font.text, style = settings.font.style_map["Bold"], size = 14.0 },
	},
	background = {
		color = colors.bg1,
		border_color = colors.yellow,
		border_width = 1,
		height = settings.item.height,
		corner_radius = settings.item.corner_radius,
	},
	popup = { align = "center", height = settings.item.height },
})

sbar.add("item", { position = "right", width = settings.group_paddings })

-- Popup items
local ssid = sbar.add("item", {
	position = "popup." .. wifi.name,
	icon = {
		font = { style = settings.font.style_map["Bold"] },
		string = icons.wifi.router,
	},
	width = popup_width,
	align = "center",
	label = {
		font = { size = 15, style = settings.font.style_map["Bold"] },
		max_chars = 18,
		string = "????????????",
	},
	background = {
		height = 2,
		color = colors.grey,
		y_offset = -15,
	},
})

local hostname = sbar.add("item", {
	position = "popup." .. wifi.name,
	icon = {
		align = "left",
		string = "Hostname:",
		width = popup_width / 2,
	},
	label = {
		max_chars = 20,
		string = "????????????",
		width = popup_width / 2,
		align = "right",
	},
})

local ip = sbar.add("item", {
	position = "popup." .. wifi.name,
	icon = {
		align = "left",
		string = "IP:",
		width = popup_width / 2,
	},
	label = {
		string = "???.???.???.???",
		width = popup_width / 2,
		align = "right",
	},
})

local mask = sbar.add("item", {
	position = "popup." .. wifi.name,
	icon = {
		align = "left",
		string = "Subnet mask:",
		width = popup_width / 2,
	},
	label = {
		string = "???.???.???.???",
		width = popup_width / 2,
		align = "right",
	},
})

local router = sbar.add("item", {
	position = "popup." .. wifi.name,
	icon = {
		align = "left",
		string = "Router:",
		width = popup_width / 2,
	},
	label = {
		string = "???.???.???.???",
		width = popup_width / 2,
		align = "right",
	},
})

local function shell_quote(s)
	return "'" .. tostring(s or ""):gsub("'", "'\\''") .. "'"
end

local function trim(s)
	return (tostring(s or ""):gsub("^%s+", ""):gsub("%s+$", ""))
end

local network_probe_cmd = [[
vpn=$(ifconfig | grep -A1 'utun.*<UP,' | grep -E 'inet (10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)' | head -1)
def=$(route -n get default 2>/dev/null | awk '/interface:/ {print $2; exit}')
svc=""; port=""; dev=""; ip=""
while IFS=$'\t' read -r s p d; do
  case "$d" in
    en*) ;;
    *) continue ;;
  esac
  cand_ip=$(ipconfig getifaddr "$d" 2>/dev/null || true)
  [ -n "$cand_ip" ] || continue
  if [ "$d" = "$def" ]; then
    svc="$s"; port="$p"; dev="$d"; ip="$cand_ip"
    break
  fi
  if [ -z "$dev" ]; then
    svc="$s"; port="$p"; dev="$d"; ip="$cand_ip"
  fi
done < <(networksetup -listnetworkserviceorder | awk '
  /^\([0-9]+\) / { sub(/^\([0-9]+\) /, ""); svc=$0; next }
  /^\(Hardware Port:/ && svc != "" {
    line=$0
    sub(/^\(Hardware Port: /, "", line)
    sub(/\)$/, "", line)
    split(line, a, ", Device: ")
    if (a[2] != "") printf "%s\t%s\t%s\n", svc, a[1], a[2]
    svc=""
  }
')
printf '%s\t%s\t%s\t%s\t%s\n' "${vpn:+1}" "$dev" "$svc" "$port" "$ip"
]]

-- Resolve active physical interface and its macOS Network Service name,
-- falling back across en* when a full-tunnel VPN owns the default route.
local function resolve_network(callback)
	sbar.exec("/bin/bash -c " .. shell_quote(network_probe_cmd), function(out)
		local line = (out or ""):match("^[^\r\n]*") or ""
		local fields = {}
		for part in (line .. "\t"):gmatch("([^\t]*)\t") do
			fields[#fields + 1] = trim(part)
		end
		local port = fields[4] or ""
		local port_lower = port:lower()
		local info = {
			has_vpn = fields[1] == "1",
			device = fields[2] or "",
			service = fields[3] or "",
			port = port,
			ip = fields[5] or "",
		}
		info.connected = info.ip ~= ""
		info.is_wifi = port_lower:find("wi%-fi") ~= nil or port_lower:find("airport") ~= nil
		callback(info)
	end)
end

-- Update network (Wi-Fi / Ethernet) and VPN status
local function update_wifi_status()
	resolve_network(function(info)
		if info.has_vpn and info.connected then
			wifi:set({
				icon = { string = "􀎡" }, -- lock.shield.fill
				label = "VPN",
			})
		elseif info.connected and info.is_wifi then
			wifi:set({
				icon = { string = icons.wifi.connected },
				label = "On",
			})
		elseif info.connected then
			wifi:set({
				icon = { string = icons.wifi.ethernet },
				label = "LAN",
			})
		else
			wifi:set({
				icon = { string = icons.wifi.disconnected },
				label = "Off",
			})
		end
	end)
end

wifi:subscribe({ "wifi_change", "system_woke", "routine", "forced" }, update_wifi_status)

local function hide_details()
	wifi:set({ popup = { drawing = false } })
end

local function toggle_details()
	local should_draw = wifi:query().popup.drawing == "off"
	if should_draw then
		wifi:set({ popup = { drawing = true } })
		sbar.exec("networksetup -getcomputername", function(result)
			hostname:set({ label = trim(result) })
		end)
		resolve_network(function(info)
			ip:set({ label = info.connected and info.ip or "Disconnected" })
			if info.connected and info.is_wifi then
				sbar.exec(
					"ipconfig getsummary " .. shell_quote(info.device) .. " | awk -F ' SSID : ' '/ SSID : / {print $2}'",
					function(result)
						local name = trim(result)
						if name:match("redacted") then
							ssid:set({ label = "Run: sudo ipconfig setverbose 1" })
						else
							ssid:set({ label = name ~= "" and name or info.service })
						end
					end
				)
			else
				ssid:set({ label = info.service ~= "" and info.service or "Disconnected" })
			end
			if info.service ~= "" then
				local svc_arg = shell_quote(info.service)
				sbar.exec(
					"networksetup -getinfo " .. svc_arg .. " | awk -F 'Subnet mask: ' '/^Subnet mask: / {print $2}'",
					function(result)
						mask:set({ label = trim(result) })
					end
				)
				sbar.exec(
					"networksetup -getinfo " .. svc_arg .. " | awk -F 'Router: ' '/^Router: / {print $2}'",
					function(result)
						router:set({ label = trim(result) })
					end
				)
			else
				mask:set({ label = "—" })
				router:set({ label = "—" })
			end
		end)
	else
		hide_details()
	end
end

wifi:subscribe("mouse.clicked", toggle_details)
wifi:subscribe("mouse.exited.global", hide_details)

local function copy_label_to_clipboard(env)
	local label = sbar.query(env.NAME).label.value
	sbar.exec("printf '%s' " .. shell_quote(label) .. " | pbcopy")
	sbar.set(env.NAME, { label = { string = icons.clipboard, align = "center" } })
	sbar.delay(1, function()
		sbar.set(env.NAME, { label = { string = label, align = "right" } })
	end)
end

ssid:subscribe("mouse.clicked", copy_label_to_clipboard)
hostname:subscribe("mouse.clicked", copy_label_to_clipboard)
ip:subscribe("mouse.clicked", copy_label_to_clipboard)
mask:subscribe("mouse.clicked", copy_label_to_clipboard)
router:subscribe("mouse.clicked", copy_label_to_clipboard)
