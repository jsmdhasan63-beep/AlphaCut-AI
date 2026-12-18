import 'dart:typed_data';

Future<void> ensureEmbeddedBackendRunning({String host = '127.0.0.1', int port = 49152}) async {}

void stopEmbeddedBackendIfOwned() {}

Future<Uint8List?> readPlatformFileBytes(String? path) async => null;

Future<String?> writePlatformFileBytes(String? path, Uint8List bytes, {String? requiredExt}) async => path;

Future<String?> loadSavedBackendUrl() async => null;

Future<void> saveBackendUrl(String url) async {}

Future<Uint8List?> runLocalMobileCutout(
  Uint8List imageBytes, {
  required String quality,
  required String backdrop,
  required String aspectRatio,
}) async =>
    null;

Future<Map<String, String>> loadSavedApiKeys() async => <String, String>{};

Future<void> saveApiKeys(Map<String, String> keys) async {}
