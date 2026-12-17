#!/usr/bin/env bash
# Partner — GitHub command-line installer for Linux and macOS.
#
# Usage (one line, no checkout needed):
#   curl -fsSL https://raw.githubusercontent.com/zty522/partner/main/scripts/install.sh | bash
#
# Or from a checkout:
#   bash scripts/install.sh [--dir DIR] [--repo URL] [--branch NAME]
#                           [--python BIN] [--bin-dir DIR] [--system-site-packages]
#
# What it does:
#   1. clones https://github.com/zty522/partner.git into ~/.partner
#      (or updates an existing checkout with `git pull --ff-only`);
#   2. creates a private virtualenv in <dir>/.venv and installs the package in
#      editable mode (`pip install -e .`), which also installs the `partner`
#      console command;
#   3. links `partner` into ~/.local/bin (or --bin-dir) and prints how to start.
#
# Nothing is installed system-wide and no sudo is needed. The repository copy
# under the install directory is the code that runs: update it by re-running
# this script (or `cd <dir> && git pull --ff-only`). User data (workspace,
# logs, API settings) lives outside the checkout, so updating never touches it.

set -euo pipefail

REPO_URL="${PARTNER_REPO_URL:-https://github.com/zty522/partner.git}"
INSTALL_DIR="${PARTNER_INSTALL_DIR:-$HOME/.partner}"
BRANCH="${PARTNER_BRANCH:-}"
PYTHON_BIN="${PARTNER_PYTHON:-}"
BIN_DIR="${PARTNER_BIN_DIR:-$HOME/.local/bin}"
SYSTEM_SITE_PACKAGES="${PARTNER_VENV_SYSTEM_SITE_PACKAGES:-0}"
MIN_PY_MAJOR=3
MIN_PY_MINOR=10

say() { printf '%s\n' "$*"; }
info() { say "[partner] $*"; }
warn() { printf '%s\n' "[partner] 警告: $*" >&2; }
die() { printf '%s\n' "[partner] 错误: $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Partner GitHub 命令行安装脚本（Linux / macOS）

用法:
  curl -fsSL https://raw.githubusercontent.com/zty522/partner/main/scripts/install.sh | bash
  bash scripts/install.sh [选项]

选项:
  -d, --dir DIR           安装目录（默认: ~/.partner，也可用 PARTNER_INSTALL_DIR）
      --repo URL          Git 仓库地址（默认: https://github.com/zty522/partner.git）
      --branch NAME       克隆/更新指定分支（默认: 仓库默认分支）
      --python BIN        指定用于创建虚拟环境的 Python（默认自动找 python3.10+）
      --bin-dir DIR       partner 命令链接目录（默认: ~/.local/bin；设为空字符串则不建链接）
      --system-site-packages
                          创建虚拟环境时复用系统已安装的 Python 包（离线/受限环境备用；
                          默认是干净虚拟环境）
      --no-link           不在 --bin-dir 创建 partner 链接（等价于 --bin-dir ""）
  -h, --help              显示本帮助

环境变量: PARTNER_INSTALL_DIR、PARTNER_REPO_URL、PARTNER_BRANCH、PARTNER_PYTHON、
          PARTNER_BIN_DIR、PARTNER_VENV_SYSTEM_SITE_PACKAGES（0/1）

装好之后:
  partner                启动 Partner（网页默认 http://127.0.0.1:8765/）
  partner --help         查看全部启动参数
EOF
}

expand_tilde() {
  case "$1" in
    "~") printf '%s' "$HOME" ;;
    "~/"*) printf '%s' "$HOME/${1#\~/}" ;;
    *) printf '%s' "$1" ;;
  esac
}

make_absolute() {
  case "$1" in
    "") printf '%s' "" ;;
    /*) printf '%s' "$1" ;;
    *) printf '%s/%s' "$PWD" "$1" ;;
  esac
}

# --- parse arguments ---------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    -d|--dir) [ $# -ge 2 ] || die "--dir 需要一个目录参数"; INSTALL_DIR="$2"; shift 2 ;;
    --dir=*) INSTALL_DIR="${1#*=}"; shift ;;
    --repo) [ $# -ge 2 ] || die "--repo 需要一个地址参数"; REPO_URL="$2"; shift 2 ;;
    --repo=*) REPO_URL="${1#*=}"; shift ;;
    --branch) [ $# -ge 2 ] || die "--branch 需要一个分支名"; BRANCH="$2"; shift 2 ;;
    --branch=*) BRANCH="${1#*=}"; shift ;;
    --python) [ $# -ge 2 ] || die "--python 需要一个可执行文件路径"; PYTHON_BIN="$2"; shift 2 ;;
    --python=*) PYTHON_BIN="${1#*=}"; shift ;;
    --bin-dir) [ $# -ge 2 ] || die "--bin-dir 需要一个目录参数"; BIN_DIR="$2"; shift 2 ;;
    --bin-dir=*) BIN_DIR="${1#*=}"; shift ;;
    --system-site-packages) SYSTEM_SITE_PACKAGES=1; shift ;;
    --no-system-site-packages) SYSTEM_SITE_PACKAGES=0; shift ;;
    --no-link) BIN_DIR=""; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: $1（用 --help 查看用法）" ;;
  esac
done

INSTALL_DIR="$(make_absolute "$(expand_tilde "$INSTALL_DIR")")"
BIN_DIR="$(make_absolute "$(expand_tilde "$BIN_DIR")")"

if [ -z "$INSTALL_DIR" ] || [ "$INSTALL_DIR" = "/" ]; then
  die "安装目录不能为空或根目录；请用 --dir 指定一个子目录（默认 ~/.partner）。"
fi
if [ "$INSTALL_DIR" = "$HOME" ]; then
  die "安装目录不能是家目录本身；请用 --dir 指定一个子目录（默认 ~/.partner）。"
fi

# --- prerequisites -----------------------------------------------------------
case "$(uname -s 2>/dev/null || echo unknown)" in
  Linux|Darwin) ;;
  *) warn "当前系统 $(uname -s 2>/dev/null) 未在官方验证范围内；Linux/macOS 安装脚本可能仍可使用，Windows 请改用 scripts/install.ps1。" ;;
esac

if ! command -v git >/dev/null 2>&1; then
  die "未找到 git。请先安装 Git 再重试（Debian/Ubuntu: sudo apt install git；macOS: xcode-select --install 或 brew install git）。"
fi

python_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

python_version() {
  "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || printf '%s' "?"
}

PY=""
TOO_OLD=""
if [ -n "$PYTHON_BIN" ]; then
  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1 && [ ! -x "$PYTHON_BIN" ]; then
    die "找不到指定的 Python: $PYTHON_BIN（--python / PARTNER_PYTHON）。"
  fi
  if ! python_ok "$PYTHON_BIN"; then
    die "指定的 Python 版本过低: $PYTHON_BIN ($(python_version "$PYTHON_BIN"))；需要 Python ${MIN_PY_MAJOR}.${MIN_PY_MINOR} 及以上。"
  fi
  PY="$PYTHON_BIN"
else
  for candidate in python3.13 python3.12 python3.11 python3.10 python3; do
    if ! command -v "$candidate" >/dev/null 2>&1; then
      continue
    fi
    if python_ok "$candidate"; then
      PY="$candidate"
      break
    fi
    if [ -z "$TOO_OLD" ]; then
      TOO_OLD="$candidate ($(python_version "$candidate"))"
    fi
  done
  if [ -z "$PY" ]; then
    if [ -n "$TOO_OLD" ]; then
      die "找到的 Python 版本过低: $TOO_OLD；需要 Python ${MIN_PY_MAJOR}.${MIN_PY_MINOR} 及以上。请安装较新的 Python 后重试，或用 --python 指定（例如 --python /usr/bin/python3.12）。"
    fi
    die "未找到 Python 3（需要 ${MIN_PY_MAJOR}.${MIN_PY_MINOR} 及以上）。Debian/Ubuntu: sudo apt install python3 python3-venv；macOS: brew install python@3.12；也可用 --python 指定路径。"
  fi
fi

if ! "$PY" -c 'import venv, ensurepip' >/dev/null 2>&1; then
  die "当前 Python ($PY) 缺少 venv/ensurepip 模块。Debian/Ubuntu 请安装: sudo apt install python3-venv（或对应版本的 python3.X-venv）；然后重新运行本脚本。"
fi

info "使用 Python: $PY ($(python_version "$PY"))"
info "安装目录: $INSTALL_DIR"

# --- fetch or update the repository -----------------------------------------
mkdir -p "$INSTALL_DIR" || die "无法创建安装目录: $INSTALL_DIR（请检查权限或换一个 --dir）。"

if [ -d "$INSTALL_DIR/.git" ]; then
  info "发现已有仓库，更新到最新代码…"
  ( cd "$INSTALL_DIR" && git fetch origin --prune ) || die "git fetch 失败；请检查网络，或 $INSTALL_DIR 的 git 状态（例如未配置的远端）。"
  if [ -n "$BRANCH" ]; then
    ( cd "$INSTALL_DIR" && git checkout "$BRANCH" && git pull --ff-only origin "$BRANCH" ) \
      || die "更新分支 $BRANCH 失败；请先在 $INSTALL_DIR 手动处理 git 状态，或换一个 --dir。"
  else
    ( cd "$INSTALL_DIR" && git pull --ff-only ) \
      || die "git pull --ff-only 失败：本地可能有未提交的修改或分支已偏离。请先在 $INSTALL_DIR 手动处理，或换一个 --dir。"
  fi
elif [ -e "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null)" ]; then
  die "目录 $INSTALL_DIR 已存在且不是 Partner 仓库；请换一个 --dir，或先清空该目录。"
else
  info "下载 Partner 仓库到 $INSTALL_DIR …"
  if [ -n "$BRANCH" ]; then
    git clone --branch "$BRANCH" --depth 1 "$REPO_URL" "$INSTALL_DIR" \
      || die "git clone 失败；请检查网络或仓库地址: $REPO_URL"
  else
    git clone --depth 1 "$REPO_URL" "$INSTALL_DIR" \
      || die "git clone 失败；请检查网络或仓库地址: $REPO_URL"
  fi
fi

if [ ! -f "$INSTALL_DIR/pyproject.toml" ] || [ ! -d "$INSTALL_DIR/partner" ]; then
  die "$INSTALL_DIR 看起来不是完整的 Partner 仓库（缺少 pyproject.toml 或 partner/）；请检查 --repo / --branch。"
fi

# --- virtualenv + editable install ------------------------------------------
VENV_DIR="$INSTALL_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"

if [ -x "$VENV_PY" ] && ! python_ok "$VENV_PY"; then
  info "已有虚拟环境的 Python 版本过低，重建: $VENV_DIR"
  rm -rf "$VENV_DIR"
fi

if [ ! -x "$VENV_PY" ]; then
  info "创建虚拟环境: $VENV_DIR"
  if [ "$SYSTEM_SITE_PACKAGES" = "1" ]; then
    info "（--system-site-packages：复用系统已安装的 Python 包）"
    "$PY" -m venv --system-site-packages "$VENV_DIR" || die "创建虚拟环境失败: $VENV_DIR"
  else
    "$PY" -m venv "$VENV_DIR" || die "创建虚拟环境失败: $VENV_DIR"
  fi
fi
[ -x "$VENV_PY" ] || die "虚拟环境创建后仍找不到 $VENV_PY。"

info "安装 Partner 及依赖（首次可能需要几分钟，请耐心等待）…"
( cd "$INSTALL_DIR" && "$VENV_PY" -m pip install -e . ) \
  || die "pip install -e . 失败。若是网络问题可重试，或设置 PIP_INDEX_URL 使用镜像源后重跑脚本。"

if [ ! -x "$VENV_DIR/bin/partner" ]; then
  die "安装完成但未找到 partner 命令（$VENV_DIR/bin/partner）。请检查上面的 pip 输出。"
fi

# --- console wrapper + PATH link --------------------------------------------
BIN_WRAPPER="$INSTALL_DIR/bin/partner"
mkdir -p "$INSTALL_DIR/bin"
cat > "$BIN_WRAPPER" <<'EOF'
#!/bin/sh
# Partner launcher wrapper generated by scripts/install.sh.
# Runs the `partner` console command from the virtualenv next to this script.
# Symlinks are resolved so the wrapper also works when linked into a PATH dir.
SELF=$0
while [ -L "$SELF" ]; do
  LINK=$(readlink "$SELF") || break
  case $LINK in
    /*) SELF=$LINK ;;
    *) SELF=$(dirname -- "$SELF")/$LINK ;;
  esac
done
DIR=$(CDPATH= cd -- "$(dirname -- "$SELF")/.." && pwd)
exec "$DIR/.venv/bin/partner" "$@"
EOF
chmod +x "$BIN_WRAPPER"

LINKED=""
if [ -n "$BIN_DIR" ]; then
  if mkdir -p "$BIN_DIR" 2>/dev/null; then
    if [ -e "$BIN_DIR/partner" ] && [ ! -L "$BIN_DIR/partner" ]; then
      warn "$BIN_DIR/partner 已存在且不是本脚本创建的链接，未覆盖；请直接使用 $BIN_WRAPPER。"
    elif ln -sfn "$BIN_WRAPPER" "$BIN_DIR/partner" 2>/dev/null; then
      LINKED="$BIN_DIR/partner"
    else
      warn "无法在 $BIN_DIR 创建 partner 链接；请把 $INSTALL_DIR/bin 加入 PATH。"
    fi
  else
    warn "无法创建目录 $BIN_DIR；未创建 partner 链接，请使用 $BIN_WRAPPER。"
  fi
fi

# --- summary ----------------------------------------------------------------
say ""
say "Partner 安装完成"
say ""
say "  安装目录:     $INSTALL_DIR"
say "  partner 命令: $BIN_WRAPPER"
if [ -n "$LINKED" ]; then
  say "  已创建链接:   $LINKED"
fi
say ""
say "启动:"
say "  partner"
say "  # 或: $BIN_WRAPPER"
say "  # 或: cd $INSTALL_DIR && .venv/bin/python -m partner.desktop"
say ""
say "然后在浏览器打开: http://127.0.0.1:8765/"
say "首次使用: 打开页面后，在对话页输入框旁点「API 设置」，填写 base_url、model 与 API Key；"
say "          配置保存在工作区的 config/api.json，不会提交到仓库。"
say ""
say "工作区: 默认 ~/.local/share/partner-desktop/workspace（Linux/macOS），"
say "        可用 partner --workspace <目录> 或 PARTNER_WORKSPACE=<目录> 指定。"
say "常用命令:"
say "  partner --status         查看运行状态"
say "  partner --stop           停止后台服务"
say "  partner --port 9000      换一个端口启动"
say "  partner --help           查看全部启动参数"
say "升级: 重新运行本安装脚本（自动 git pull --ff-only 并重装）。"
say ""

if [ -n "$LINKED" ]; then
  case ":${PATH}:" in
    *":$BIN_DIR:"*) ;;
    *)
      say "提示: $BIN_DIR 目前不在 PATH 中；要直接输入 partner，请执行:"
      say "  export PATH=\"$BIN_DIR:\$PATH\""
      say "（可把这一行加进 ~/.bashrc 或 ~/.zshrc）"
      say ""
      ;;
  esac
fi
