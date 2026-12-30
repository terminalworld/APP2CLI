#!/usr/bin/env bash
set -euo pipefail

sudo apt-get update
sudo apt-get install -y \
  python3 python3-venv python3-pip git jq rsync \
  xvfb dbus-x11 at-spi2-core xdotool \
  build-essential cmake ninja-build pkg-config lcov

echo "Base packages installed."
echo "Install the application versions listed in environment/applications.json."
echo "Application-specific source/build trees are intentionally not bundled."
