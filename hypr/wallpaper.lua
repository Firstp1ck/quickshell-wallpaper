-- Quickshell wallpaper picker: key binding and login start for Hyprland 0.57 (Lua configuration).
-- Nothing loads this file by itself. To use it, add this to hyprland.lua, with the path of the checkout:
-- dofile(os.getenv("HOME") .. "/Github/quickshell-wallpaper/hypr/wallpaper.lua")

-- A configuration changes the defaults below with a global table it sets before it loads this file:
-- QUICKSHELL_WALLPAPER = { keys = "SUPER + CTRL + W" }
local chosen = rawget(_G, "QUICKSHELL_WALLPAPER") or {}

-- The checkout to run from is the one this file lies in. Hyprland starts the picker from there, so it
-- must stay in place. `repository` in the table names another one.
local function own_checkout()
	return debug.getinfo(1, "S").source:match("^@(/.*)/hypr/[^/]+$")
end
local repository = chosen.repository or own_checkout()
if not repository then
	error("load hypr/wallpaper.lua by its absolute path, or set QUICKSHELL_WALLPAPER.repository")
end
-- A free combination for the trial. Set keys to your preferred binding (for example "SUPER + CTRL + W"
-- once the Waypaper binding is removed): Hyprland runs every binding of a combination, so both would open.
local keys = chosen.keys or "SUPER + SHIFT + ALT + W"

-- One word for the shell, whatever the text holds.
local function quoted(text)
	return "'" .. text:gsub("'", "'\\''") .. "'"
end

local picker = quoted(repository .. "/bin/quickshell-wallpaper")

-- A function, because the monitor has to be the one under the pointer at the moment of the key press.
hl.bind(keys, function()
	local monitor = hl.get_monitor_at_cursor()
	hl.exec_cmd(picker .. " toggle " .. quoted(monitor and monitor.name or ""))
end, { description = "Open wallpaper picker" })

-- No dim_around rule: the picker draws its own scrim, which has to fade away while it peeks at the desktop.

-- Only at login, not when the configuration is reloaded. Without this the first opening has to start the picker.
hl.on("hyprland.start", function()
	hl.exec_cmd(picker .. " start")
end)
