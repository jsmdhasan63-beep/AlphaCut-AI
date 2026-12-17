import 'dart:io';
import 'dart:typed_data';

Process? _ownedBackendProcess;

Future<bool> _isPortOpen(String host, int port) async {
  try {
    final socket = await Socket.connect(host, port, timeout: const Duration(milliseconds: 350));
    await socket.close();
    return true;
  } catch (_) {
    return false;
  }
}

File? _findBundledBackendBinary() {
  final exe = File(Platform.resolvedExecutable);
  final exeDir = exe.parent;
  final sep = Platform.pathSeparator;
  final candidates = <String>[
    if (Platform.isWindows) ...[
      '${exeDir.path}${sep}backend_bin${sep}alphacut-backend.exe',
      '${exeDir.path}${sep}alphacut-backend.exe',
    ] else if (Platform.isMacOS) ...[
      '${exeDir.parent.path}${sep}Resources${sep}backend_bin${sep}alphacut-backend',
      '${exeDir.path}${sep}backend_bin${sep}alphacut-backend',
    ] else ...[
      '${exeDir.path}${sep}backend_bin${sep}alphacut-backend',
    ],
  ];
  for (final path in candidates) {
    final file = File(path);
    if (file.existsSync()) return file;
  }
  return null;
}

/// Auto-starts the bundled PyInstaller FastAPI backend when launched as a desktop app.
Future<void> ensureEmbeddedBackendRunning({String host = '127.0.0.1', int port = 49152}) async {
  if (!(Platform.isWindows || Platform.isMacOS || Platform.isLinux)) return;
  if (await _isPortOpen(host, port)) return;
  final bin = _findBundledBackendBinary();
  if (bin == null) return;
  try {
    _ownedBackendProcess = await Process.start(
      bin.path,
      const [],
      workingDirectory: bin.parent.path,
      mode: ProcessStartMode.detachedWithStdio,
    );
    for (int i = 0; i < 16; i++) {
      await Future<void>.delayed(const Duration(milliseconds: 250));
      if (await _isPortOpen(host, port)) break;
    }
  } catch (_) {
    // Non-fatal in dev/test shells without bundled binary.
  }
}

void stopEmbeddedBackendIfOwned() {
  try {
    _ownedBackendProcess?.kill();
  } catch (_) {}
  _ownedBackendProcess = null;
}

Future<Uint8List?> readPlatformFileBytes(String? path) async {
  if (path == null || path.trim().isEmpty) return null;
  try {
    final file = File(path);
    if (await file.exists()) {
      return await file.readAsBytes();
    }
  } catch (_) {}
  return null;
}

Future<String?> writePlatformFileBytes(String? path, Uint8List bytes, {String? requiredExt}) async {
  if (path == null || path.trim().isEmpty) return null;
  var targetPath = path.trim();
  if (requiredExt != null && requiredExt.isNotEmpty) {
    final extLower = requiredExt.startsWith('.') ? requiredExt.toLowerCase() : '.' + requiredExt.toLowerCase();
    if (!targetPath.toLowerCase().endsWith(extLower)) {
      targetPath = '$targetPath$extLower';
    }
  }
  final file = File(targetPath);
  await file.parent.create(recursive: true);
  await file.writeAsBytes(bytes, flush: true);
  return file.path;
}
