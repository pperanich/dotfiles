-- The personal fleet's Rex hosts, linked to ~/.config/rex/hosts.lua by this
-- profile; init.lua declares each one. A profile without the link has none.
local hosts = {}

-- Hosts that run the Rex login server (my.rex.loginServer). It admits admin
-- workstations only; ssh reaches the same account when the tailnet port is shut.
for _, host in ipairs({ "pp-nas1", "pp-router1", "pp-wsl1" }) do
	hosts[#hosts + 1] = {
		label = host,
		endpoints = { "http://" .. host .. ".pp-ts:7297", "ssh://" .. host .. ".pp-ts" },
	}
end

-- pp-wd1 shares mirrored networking with pp-wsl1 (:7297), so Windows Rex uses :7298.
hosts[#hosts + 1] = { label = "pp-wd1", endpoints = { "http://pp-wd1.pp-ts:7298" } }
hosts[#hosts + 1] = { label = "pp-ms1", endpoints = { "ssh://pp-ms1.pp-ts" } }
hosts[#hosts + 1] = { label = "pp-ms1-hermes", endpoints = { "http://pp-ms1.pp-ts:7298" } }
hosts[#hosts + 1] = { label = "pp-wsl1-hermes", endpoints = { "http://hermes@pp-wsl1.pp-ts:7297" } }

return hosts
