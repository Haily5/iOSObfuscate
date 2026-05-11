# macOS App 打包

这个项目是交互式命令行工具。打包时使用 Nuitka 的 macOS app bundle，并开启 console mode，这样别人双击 `.app` 时会打开控制台窗口运行菜单。

## 1. 准备非 Apple Python

Nuitka 不能用 macOS 自带的 Apple Python 构建 standalone/app。请先安装 python.org 或 Homebrew Python，然后在项目里创建虚拟环境：

```bash
/path/to/python3 -m venv .build-venv
.build-venv/bin/python -m pip install -U pip
.build-venv/bin/python -m pip install -r requirements.txt
```

## 2. 构建 app

```bash
PYTHON_BIN="$PWD/.build-venv/bin/python" scripts/build_macos_app.sh
```

默认输出：

```text
dist/ObjCObfuscator.app
```

## 3. 可选参数

```bash
APP_NAME="Objective-C 混淆工具" \
APP_VERSION="1.0.0" \
PYTHON_BIN="$PWD/.build-venv/bin/python" \
scripts/build_macos_app.sh
```

如果 Xcode 的 `libclang.dylib` 不在默认路径，可以指定：

```bash
LIBCLANG="/path/to/libclang.dylib" \
PYTHON_BIN="$PWD/.build-venv/bin/python" \
scripts/build_macos_app.sh
```

脚本会把 `libclang.dylib` 一起放进 `.app`，目标机器通常不需要额外安装 Xcode 才能运行代码扫描。

## 4. 发给别人前要注意

如果要给别人的 Mac 直接运行，建议使用 python.org 的 **universal2** Python 重新创建构建环境，而不是 Homebrew Python。Homebrew Python 通常只适合当前机器架构，并且会把最低 macOS 版本编得很新。

推荐：

```bash
/Library/Frameworks/Python.framework/Versions/3.12/bin/python3 -m venv .build-venv
.build-venv/bin/python -m pip install -U pip
.build-venv/bin/python -m pip install -r requirements.txt
PYTHON_BIN="$PWD/.build-venv/bin/python" scripts/build_macos_app.sh
```

打包后检查兼容性：

```bash
file dist/ObjCObfuscator.app/Contents/MacOS/ObjCObfuscator.app
otool -l dist/ObjCObfuscator.app/Contents/MacOS/ObjCObfuscator.app | grep -A3 LC_BUILD_VERSION
```

如果显示 `arm64`，Intel Mac 打不开；如果 `minos` 显示 `26.0`，低于 macOS 26 的机器打不开。

另外，如果没有 Apple Developer ID 签名和 notarization，别人从微信/网盘/浏览器下载后，macOS Gatekeeper 可能提示“无法验证开发者”或“已损坏”。临时解决方式是在对方机器上运行：

```bash
xattr -cr /path/to/ObjCObfuscator.app
```

更正规的分发方式是使用 Developer ID 证书签名并 notarize。
