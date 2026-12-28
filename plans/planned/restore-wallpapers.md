# Restore wallpapers at login

The picker changes wallpapers for one session. After login the existing Hyprland startup script chooses a random still. The picker should restore the last confirmed assignment to each connected monitor, including stills, GIFs and videos.

- Save current assignments separately from browsing preferences and Undo. Store the still and its fit below motion, plus the confirmed animation and its fit. Serialize writes with other picker and CLI actions. Only update the outputs each action confirmed, including Undo and Stop animation.
- Use exact connector names at restore. Keep saved outputs that are disconnected. Restore stills before starting motion so a missing file, decoder or renderer leaves the still in place. Preserve saved data if a restore fails. Expose an explicit restore command for Hyprland autostart. Opening or starting the picker does not restore anything, and the app does not edit Hyprland configuration.
- Verify fresh-process and fresh-session restore, mixed outputs, fit modes, failures and unchanged still-only behavior. Seed the local saved state from the verified current wallpaper layers. Remove the random script from the local startup list while leaving its keyboard shortcut available.
