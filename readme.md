# ObjCObfuscator

Objective-C 工程混淆辅助工具，支持扫描工程资源和代码符号，生成映射表，并按映射执行混淆。

## macOS App 打包

打包脚本：

```bash
scripts/build_macos_app.sh
```

这个脚本使用 Nuitka 构建 macOS `.app`，并把 `libclang.dylib` 一起放进 App 包里。打包后双击 `.app` 会打开控制台窗口运行菜单。

### 1. 准备构建环境

Nuitka 不能使用 macOS 自带的 Apple Python 构建可分发 App。请使用 python.org 或 Homebrew Python 创建 `.build-venv`：

```bash
/path/to/python3 -m venv .build-venv
.build-venv/bin/python -m pip install -U pip
.build-venv/bin/python -m pip install -r requirements.txt
```

如果本机已经有 `.build-venv`，可以直接进入下一步。

### 2. 执行打包

```bash
PYTHON_BIN="$PWD/.build-venv/bin/python" scripts/build_macos_app.sh
```

默认输出：

```text
dist/ObjCObfuscator.app
dist/ObjCObfuscator.zip
```

### 3. 常用参数

指定 App 名称和版本：

```bash
APP_NAME="ObjCObfuscator" \
APP_VERSION="1.0.0" \
PYTHON_BIN="$PWD/.build-venv/bin/python" \
scripts/build_macos_app.sh
```

指定 `libclang.dylib` 路径：

```bash
LIBCLANG="/path/to/libclang.dylib" \
PYTHON_BIN="$PWD/.build-venv/bin/python" \
scripts/build_macos_app.sh
```

默认 `LIBCLANG` 路径是：

```text
/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/libclang.dylib
```

### 4. 分发前检查

```bash
file dist/ObjCObfuscator.app/Contents/MacOS/ObjCObfuscator.app
otool -l dist/ObjCObfuscator.app/Contents/MacOS/ObjCObfuscator.app | grep -A3 LC_BUILD_VERSION
```

注意：

- 如果只显示 `arm64`，Intel Mac 不能运行。
- 如果 `minos` 版本较高，低版本 macOS 不能运行。
- 如果没有 Developer ID 签名和 notarization，别人下载后可能看到“无法验证开发者”或“已损坏”。临时处理方式：

```bash
xattr -cr /path/to/ObjCObfuscator.app
```

更详细的打包说明见：

```text
docs/macos_app_build.md
```
