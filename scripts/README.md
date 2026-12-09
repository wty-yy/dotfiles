# Common Scripts

- [auto_remote_config](./auto_remote_config/): Add ssh and noVNC to a remote computer, and add it to zerotier network.
- [codex_api_config.py](./codex_api_config.py): Generate and optionally install Codex `config.toml` and `auth.json` for a custom API key.
- [codex_vscode_extension_add_proxy.sh](./codex_vscode_extension_add_proxy.sh): Modify codex vscode extension to add proxy port.
- [docker/clean_cache.sh](./docker/clean_cache.sh): Clean apt, VSCode Server, ROS/Gazebo, pip, and HuggingFace cache directories inside containers.
- [kitty](./kitty/): Install Kitty and configure Ubuntu GNOME menu entries, PATH, shortcuts, context menu, personal settings, and Kitty + Tmux Scheme A session persistence.
- [reencode_videos.py](./reencode_videos.py): Use Python control `ffmpeg` CLI to reencode videos.
- [setup_clash.sh](./setup_clash.sh): Automatically install clash-core and configure url to auto update subscription.
- [tinyimg](./tinyimg/tinyimg.py): Batch compress images offline by default (perceptual SSIM + MozJPEG/libimagequant/oxipng/WebP/AVIF/JXL) or via the TinyPNG API (`--online`), with optional local resizing and `*_origin` backups.
