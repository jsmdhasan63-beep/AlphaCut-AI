import 'dart:async';
import 'dart:convert';
import 'dart:ui' show ImageFilter;

import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';
import 'desktop_runtime_stub.dart' if (dart.library.io) 'desktop_runtime_io.dart';
import 'studio_theme.dart';

void main() => runApp(const AlphaCutApp());

class AlphaCutApp extends StatefulWidget {
  const AlphaCutApp({super.key});
  @override
  State<AlphaCutApp> createState() => _AlphaCutAppState();
}

class _AlphaCutAppState extends State<AlphaCutApp> {
  int themeIndex = 0;
  @override
  Widget build(BuildContext context) => MaterialApp(
        title: 'AlphaCut AI Studio',
        debugShowCheckedModeBanner: false,
        theme: StudioTheme.build(StudioPalette.presets[themeIndex]),
        home: StudioHome(onCycleTheme: () => setState(() => themeIndex = (themeIndex + 1) % StudioPalette.presets.length), theme: StudioPalette.presets[themeIndex]),
      );
}

class StudioHome extends StatefulWidget {
  const StudioHome({super.key, required this.onCycleTheme, required this.theme});
  final VoidCallback onCycleTheme;
  final StudioPalette theme;
  @override
  State<StudioHome> createState() => _StudioHomeState();
}

class _StudioHomeState extends State<StudioHome> {
  int mode = 0;
  String imageQuality = 'Fast';
  String videoQuality = 'Fast';
  String aiQuality = 'Fast';
  String imageBackdrop = 'Alpha';
  String videoBackdrop = 'Alpha';
  String imageAspect = 'Original';
  String videoAspect = 'Original';
  String provider = '';
  String imageEngine = '';
  String videoEngine = '';
  String imageSubModel = '';
  String videoSubModel = '';
  String aiSubModel = '';
  bool internetConnected = true;
  Map<String, dynamic>? availableModelsData;
  bool syncingModels = false;
  String selectedTool = 'Generate & Motion';
  String camera = 'Dolly';
  String look = 'kodak_film';
  PlatformFile? imageFile;
  PlatformFile? videoFile;
  List<PlatformFile> references = [];
  String? notice;
  bool isProcessing = false;
  int activeLoadingWorkspace = -1;
  int imageRevealTick = 0;
  int videoRevealTick = 0;
  int aiRevealTick = 0;
  bool bridgeActive = false;
  String selectedTrack = 'V1';
  String? bridgeSessionId;
  List<String> bridgeTracks = List.generate(6, (i) => 'V${i + 1}');
  Uint8List? imageOutput;
  Uint8List? aiOutput;
  String? aiOutputFilename;
  bool videoValidated = false;
  bool _promoVisible = true;
  int _promoSlide = 0;
  int nvInstalledCount = 0;
  bool nvBoltInstalled = false;
  bool nvVlInstalled = false;
  bool nvDownloading = false;
  String? nvActiveModel;
  bool _nvStatusInitialized = false;
  Map<String, dynamic>? systemCapabilities;
  Map<String, dynamic>? updateInfo;
  bool checkingUpdate = false;
  bool applyingUpdate = false;
  Timer? _promoTimer;
  Timer? _promoHideTimer;

  String get _updatePlatform {
    switch (defaultTargetPlatform) {
      case TargetPlatform.android:
        return 'android';
      case TargetPlatform.macOS:
        return 'macos';
      case TargetPlatform.windows:
        return 'windows';
      default:
        return 'linux';
    }
  }

  @override
  void initState() {
    super.initState();
    _startPromoBannerCycle();
    _verifyBridgeLaunch();
    _refreshNvidiaStatus();
    _syncAvailableModels();
    _checkAppUpdate();
    unawaited(ensureEmbeddedBackendRunning().then((_) {
      if (mounted) {
        _refreshNvidiaStatus();
        _syncAvailableModels();
        _checkAppUpdate();
      }
    }));
  }

  Future<void> _checkAppUpdate({bool showFeedback = false}) async {
    if (mounted) setState(() => checkingUpdate = true);
    try {
      final uri = _apiUri('/api/system/update-check').replace(queryParameters: {'platform': _updatePlatform});
      final resp = await http.get(uri).timeout(const Duration(seconds: 4));
      if (resp.statusCode == 200 && mounted) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        setState(() {
          updateInfo = data;
          if (showFeedback) {
            if (data['available'] == true) {
              notice = 'Update available: v${data['latest_version']} (current ${data['current_version']}).';
            } else {
              notice = (data['reason'] as String?) ?? 'You are running the latest version (${data['current_version']}).';
            }
          }
        });
      }
    } catch (_) {
      if (showFeedback && mounted) showNotice('Could not reach update check endpoint.');
    } finally {
      if (mounted) setState(() => checkingUpdate = false);
    }
  }

  Future<void> _applyAppUpdate() async {
    if (applyingUpdate) return;
    setState(() {
      applyingUpdate = true;
      notice = 'Downloading update package (API keys preserved in OS app-data)…';
    });
    try {
      final resp = await http.post(_apiUri('/api/system/update-apply'), body: {'platform': _updatePlatform, 'install': 'true'}).timeout(const Duration(minutes: 3));
      final data = jsonDecode(resp.body) as Map<String, dynamic>;
      if (resp.statusCode != 200) throw Exception(data['detail'] ?? 'Update apply failed.');
      final msg = (data['message'] as String?) ?? 'Update downloaded cleanly.';
      if (defaultTargetPlatform == TargetPlatform.android) {
        final assetUrl = ((updateInfo?['asset'] as Map<String, dynamic>?)?['download_url'] as String?) ?? '';
        if (assetUrl.startsWith('https://')) {
          unawaited(launchUrl(Uri.parse(assetUrl), mode: LaunchMode.externalApplication));
        }
      }
      if (mounted) showNotice(msg);
    } catch (err) {
      if (mounted) showNotice('Update failed: $err');
    } finally {
      if (mounted) setState(() => applyingUpdate = false);
    }
  }

  Future<void> _syncAvailableModels({bool forceLive = false, bool showFeedback = false}) async {
    if (mounted) setState(() => syncingModels = true);
    try {
      final uri = _apiUri(forceLive ? '/api/models/sync' : '/api/models/available');
      final resp = forceLive
          ? await http.post(uri).timeout(const Duration(seconds: 6))
          : await http.get(uri).timeout(const Duration(seconds: 3));
      if (resp.statusCode == 200 && mounted) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        setState(() {
          availableModelsData = data;
          internetConnected = (data['internet_connected'] as bool?) ?? internetConnected;
          final count = (data['available_count'] as int?) ?? 0;
          if (showFeedback) {
            notice = count > 0
                ? 'Synced $count available model provider(s).'
                : 'Add an API key or install a local model to unlock models.';
          }
        });
      }
    } catch (_) {
      if (showFeedback && mounted) showNotice('Could not reach backend to sync models.');
    } finally {
      if (mounted) setState(() => syncingModels = false);
    }
  }

  void _startPromoBannerCycle() {
    _promoVisible = true;
    _promoHideTimer = Timer(const Duration(seconds: 5), () {
      if (mounted) setState(() => _promoVisible = false);
    });
    _promoTimer = Timer.periodic(const Duration(seconds: 10), (_) {
      if (!mounted) return;
      setState(() {
        _promoSlide = (_promoSlide + 1) % 2;
        _promoVisible = true;
      });
      _promoHideTimer?.cancel();
      _promoHideTimer = Timer(const Duration(seconds: 5), () {
        if (mounted) setState(() => _promoVisible = false);
      });
    });
  }

  void _autoActivateNvidiaInUI(String modelId) {
    final targetQuality = modelId.contains('Bolt') ? 'Fast' : 'Better';
    final shortName = modelId.split('/').last;
    setState(() {
      nvActiveModel = modelId;
      imageQuality = targetQuality;
      videoQuality = targetQuality;
      imageEngine = 'NVIDIA Offline';
      videoEngine = 'NVIDIA Offline';
      imageSubModel = modelId;
      videoSubModel = modelId;
      notice = 'Auto-activated offline NVIDIA model: $shortName ($targetQuality Mode).';
    });
  }

  Future<void> _refreshNvidiaStatus({bool autoActivateOnNewInstall = false}) async {
    try {
      final resp = await http.get(_apiUri('/api/nvidia/status')).timeout(const Duration(seconds: 2));
      if (resp.statusCode == 200 && mounted) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        final boltNow = ((data['fast_model'] as Map<String, dynamic>?)?['weights_present'] as bool?) ?? false;
        final vlNow = ((data['better_model'] as Map<String, dynamic>?)?['weights_present'] as bool?) ?? false;
        final runningNow = ((data['download_job'] as Map<String, dynamic>?)?['running'] as bool?) ?? false;
        final activeNow = data['active_model'] as String?;
        String? newlyInstalled;
        if (_nvStatusInitialized) {
          if (!nvBoltInstalled && boltNow) newlyInstalled = (data['fast_model'] as Map<String, dynamic>?)?['id'] as String?;
          if (!nvVlInstalled && vlNow) newlyInstalled = (data['better_model'] as Map<String, dynamic>?)?['id'] as String?;
        }
        setState(() {
          nvInstalledCount = (data['installed_count'] as int?) ?? 0;
          nvBoltInstalled = boltNow;
          nvVlInstalled = vlNow;
          nvDownloading = runningNow;
          nvActiveModel = activeNow;
          _nvStatusInitialized = true;
          if (data['capabilities'] is Map<String, dynamic>) {
            systemCapabilities = data['capabilities'] as Map<String, dynamic>;
          }
        });
        final triggerModel = newlyInstalled ?? (autoActivateOnNewInstall && !runningNow ? activeNow : null);
        if (triggerModel != null) {
          await _syncAvailableModels();
          _autoActivateNvidiaInUI(triggerModel);
        } else if (newlyInstalled != null) {
          await _syncAvailableModels();
        }
        if (runningNow && mounted) {
          Future<void>.delayed(const Duration(seconds: 2), () {
            if (mounted) _refreshNvidiaStatus(autoActivateOnNewInstall: true);
          });
        }
      }
    } catch (_) { /* Offline or backend not started yet. */ }
  }

  Future<Map<String, dynamic>?> _fetchCapabilities() async {
    try {
      final resp = await http.get(_apiUri('/api/system/capabilities')).timeout(const Duration(seconds: 2));
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        if (mounted) setState(() => systemCapabilities = data);
        return data;
      }
    } catch (_) { /* Offline fallback handled cleanly by caller. */ }
    return systemCapabilities;
  }

  Map<String, dynamic> _modelFallbackSpec(String modelId) => modelId.contains('Bolt')
      ? {
          'match_status': 'partial_warning',
          'match_badge': 'Verify Hardware Match',
          'reason': 'Requires local NVIDIA Bolt-E4B weights (~6.71 GiB). Recommended: 6–8 GB VRAM and 16 GB RAM.',
          'requirements': {
            'role': 'Fast',
            'download_gib': 6.71,
            'min_vram_gb': 4.0,
            'recommended_vram_gb': 6.0,
            'required_ram_gb': 16.0,
            'required_gpu': 'Single NVIDIA GPU (CUDA, 6–8 GB VRAM recommended)',
          },
        }
      : {
          'match_status': 'partial_warning',
          'match_badge': 'Verify Hardware Match',
          'reason': 'Requires local NVIDIA Nano-VL-8B-V1 weights (~16.26 GiB). Recommended: 12–16 GB VRAM and 24 GB RAM.',
          'requirements': {
            'role': 'Better',
            'download_gib': 16.26,
            'min_vram_gb': 8.0,
            'recommended_vram_gb': 12.0,
            'required_ram_gb': 24.0,
            'required_gpu': 'Single NVIDIA GPU (CUDA, 12–16 GB VRAM recommended)',
          },
        };

  Future<void> _openNvidiaConfirmDialog(String modelId) async {
    unawaited(_fetchCapabilities());
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) {
        final caps = systemCapabilities ?? <String, dynamic>{};
        final cpu = (caps['cpu'] as Map<String, dynamic>?) ?? <String, dynamic>{};
        final gpu = (caps['gpu'] as Map<String, dynamic>?) ?? <String, dynamic>{};
        final disk = (caps['disk'] as Map<String, dynamic>?) ?? <String, dynamic>{};
        final models = (caps['models'] as Map<String, dynamic>?) ?? <String, dynamic>{};
        final assessment = (models[modelId] as Map<String, dynamic>?) ?? _modelFallbackSpec(modelId);
        final req = (assessment['requirements'] as Map<String, dynamic>?) ?? (_modelFallbackSpec(modelId)['requirements'] as Map<String, dynamic>);
        final status = (assessment['match_status'] as String?) ?? 'partial_warning';
        final Color badgeColor = status == 'compatible'
            ? const Color(0xFF55E6A0)
            : (status == 'incompatible' ? const Color(0xFFFF7A7A) : const Color(0xFFFFD28D));

        Widget specRow(String label, String value) => Padding(
          padding: const EdgeInsets.symmetric(vertical: 3),
          child: Row(children: [
            Text(label, style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 11)),
            const SizedBox(width: 10),
            Expanded(child: Text(value, textAlign: TextAlign.right, style: StudioTheme.textStyle(fontSize: 11, fontWeight: FontWeight.w600))),
          ]),
        );

        final cpuName = (cpu['name'] as String?) ?? 'Detected when backend runs';
        final ramStr = cpu['total_ram_gb'] != null ? '${cpu['total_ram_gb']} GB (${cpu['available_ram_gb'] ?? '?'} GB free)' : 'Unknown';
        final gpuName = gpu['name'] != null ? '${gpu['name']} (${gpu['vendor'] ?? ''})' : 'None / Shared graphics';
        final vramStr = gpu['vram_gb'] != null ? '${gpu['vram_gb']} GB' : 'Shared / N/A';
        final diskStr = disk['free_gib'] != null ? '${disk['free_gib']} GiB free' : 'Unknown';

        return Dialog(
          backgroundColor: const Color(0xFF161616),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: const BorderSide(color: Color(0xFF343434))),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 520),
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(20),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text('HARDWARE CAPABILITY CHECK', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, fontWeight: FontWeight.w600, letterSpacing: 1.0)),
                      const SizedBox(height: 4),
                      Text('Download ${modelId.split('/').last}', style: StudioTheme.textStyle(fontSize: 16, fontWeight: FontWeight.w700)),
                    ]),
                  ),
                  const SizedBox(width: 8),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                    decoration: BoxDecoration(color: badgeColor.withValues(alpha: 0.14), borderRadius: BorderRadius.circular(999), border: Border.all(color: badgeColor.withValues(alpha: 0.5))),
                    child: Text((assessment['match_badge'] as String?) ?? 'Check Hardware', style: StudioTheme.textStyle(color: badgeColor, fontSize: 10, fontWeight: FontWeight.w700)),
                  ),
                ]),
                const SizedBox(height: 10),
                Text((assessment['reason'] as String?) ?? '', style: StudioTheme.textStyle(color: const Color(0xFFB5B5B5), fontSize: 11, height: 1.4)),
                const SizedBox(height: 14),
                Container(
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(color: const Color(0xFF111111), borderRadius: BorderRadius.circular(10), border: const Border.fromBorderSide(BorderSide(color: Color(0xFF282828)))),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text('YOUR SYSTEM HARDWARE', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, fontWeight: FontWeight.w600, letterSpacing: 1.0)),
                    const SizedBox(height: 6),
                    specRow('CPU', cpuName),
                    specRow('System RAM', ramStr),
                    specRow('GPU', gpuName),
                    specRow('VRAM', vramStr),
                    specRow('Free Disk', diskStr),
                  ]),
                ),
                const SizedBox(height: 10),
                Container(
                  padding: const EdgeInsets.all(12),
                  decoration: BoxDecoration(color: const Color(0xFF111111), borderRadius: BorderRadius.circular(10), border: const Border.fromBorderSide(BorderSide(color: Color(0xFF282828)))),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text('MODEL REQUIREMENT', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, fontWeight: FontWeight.w600, letterSpacing: 1.0)),
                    const SizedBox(height: 6),
                    specRow('Model', '${modelId.split('/').last} (${req['role']})'),
                    specRow('Download', '~${req['download_gib']} GiB'),
                    specRow('VRAM Needed', '${req['min_vram_gb']} GB min · ${req['recommended_vram_gb']} GB rec.'),
                    specRow('RAM Needed', '${req['required_ram_gb']} GB RAM'),
                    specRow('Compute', '${req['required_gpu']}'),
                  ]),
                ),
                const SizedBox(height: 16),
                Row(mainAxisAlignment: MainAxisAlignment.end, children: [
                  TextButton(onPressed: () => Navigator.of(ctx).pop(false), child: const Text('Cancel')),
                  const SizedBox(width: 8),
                  FilledButton.icon(
                    onPressed: () => Navigator.of(ctx).pop(true),
                    icon: const Icon(Icons.download_outlined, size: 16),
                    label: const Text('Confirm & Download'),
                  ),
                ]),
              ]),
            ),
          ),
        );
      },
    );
    if (confirmed == true) {
      await _downloadNvidiaModel(modelId);
    }
  }

  Future<void> _openStudioMenu() async {
    unawaited(_refreshNvidiaStatus());
    await showDialog<void>(
      context: context,
      builder: (ctx) {
        final caps = systemCapabilities;
        final cpu = (caps?['cpu'] as Map<String, dynamic>?) ?? const {};
        final gpu = (caps?['gpu'] as Map<String, dynamic>?) ?? const {};
        final hwLine = caps != null
            ? '${cpu['name'] ?? 'CPU'} · ${cpu['total_ram_gb'] ?? '?'} GB RAM · ${gpu['name'] ?? 'No GPU'}'
            : 'CPU / GPU hardware check runs on download confirmation.';

        return Dialog(
          backgroundColor: const Color(0xFF161616),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: const BorderSide(color: Color(0xFF343434))),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 440),
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(18),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
                Row(children: [
                  Expanded(child: Text('Plugins & Offline Models', style: StudioTheme.textStyle(fontSize: 15, fontWeight: FontWeight.w700))),
                  IconButton(onPressed: () => Navigator.of(ctx).pop(), icon: const Icon(Icons.close, size: 18), tooltip: 'Close menu'),
                ]),
                const SizedBox(height: 10),
                Row(children: [
                  Expanded(child: Text('Plugins', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.6))),
                  Text(bridgeActive ? 'Connected' : 'Standalone', style: StudioTheme.textStyle(color: Theme.of(context).colorScheme.primary, fontSize: 10, fontWeight: FontWeight.w600)),
                ]),
                const SizedBox(height: 4),
                Text('DaVinci Resolve · Premiere Pro · After Effects · CapCut', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10)),
                const SizedBox(height: 8),
                if (bridgeActive)
                  _bridgeControlsBar()
                else
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.all(10),
                    decoration: BoxDecoration(color: const Color(0xFF121212), borderRadius: BorderRadius.circular(8), border: const Border.fromBorderSide(BorderSide(color: Color(0xFF282828)))),
                    child: Text('Launch from a supported NLE bridge to unlock V1–V6 tracks and timeline insertion.', style: StudioTheme.textStyle(color: const Color(0xFF8C8C8C), fontSize: 10)),
                  ),
                const Divider(height: 24, color: Color(0xFF2A2A2A)),
                _nvidiaModelsCard(hwSummary: hwLine, onAfterAction: () => Navigator.of(ctx).pop()),
                const Divider(height: 20, color: Color(0xFF2A2A2A)),
                Row(children: [
                  Expanded(
                    child: Text(
                      'App 0.3.0-beta · Keys preserved in AppData',
                      style: StudioTheme.textStyle(color: const Color(0xFF8C8C8C), fontSize: 10),
                    ),
                  ),
                  TextButton(
                    onPressed: checkingUpdate
                        ? null
                        : () {
                            Navigator.of(ctx).pop();
                            _checkAppUpdate(showFeedback: true);
                          },
                    child: Text(checkingUpdate ? 'Checking…' : 'Check Updates', style: const TextStyle(fontSize: 10)),
                  ),
                ]),
              ]),
            ),
          ),
        );
      },
    );
  }

  Future<void> _locateNvidiaModel(String modelId) async {
    final folder = await FilePicker.platform.getDirectoryPath(dialogTitle: 'Locate $modelId folder');
    if (folder == null || folder.trim().isEmpty) return;
    try {
      final resp = await http.post(_apiUri('/api/nvidia/locate'), body: {'model_id': modelId, 'local_path': folder});
      final data = jsonDecode(resp.body) as Map<String, dynamic>;
      if (resp.statusCode != 200) throw Exception(data['detail'] ?? 'Invalid local model path.');
      await _refreshNvidiaStatus();
      await _syncAvailableModels();
      if (data['auto_activated'] == true) {
        _autoActivateNvidiaInUI(modelId);
      } else if (mounted) {
        showNotice('Located $modelId cleanly ($nvInstalledCount / 2).');
      }
    } catch (err) { if (mounted) showNotice('$err'); }
  }

  Future<void> _downloadNvidiaModel(String modelId) async {
    setState(() { nvDownloading = true; notice = 'Checking local models & downloading $modelId…'; });
    try {
      final resp = await http.post(_apiUri('/api/nvidia/download'), body: {'model_id': modelId});
      final data = jsonDecode(resp.body) as Map<String, dynamic>;
      if (resp.statusCode != 200) throw Exception(data['detail'] ?? 'Download could not start.');
      await _refreshNvidiaStatus(autoActivateOnNewInstall: true);
      if (mounted && data['already_complete'] == true) {
        _autoActivateNvidiaInUI(modelId);
      } else if (mounted) {
        showNotice((data['message'] as String?) ?? 'NVIDIA download check started (existing models preserved).');
      }
    } catch (err) {
      if (mounted) setState(() { nvDownloading = false; notice = '$err'; });
    }
  }

  Future<void> _verifyBridgeLaunch() async {
    final params = Uri.base.queryParameters;
    final host = params['bridge'];
    final token = params['bridge_token'];
    if (!const {'resolve', 'premiere', 'ae', 'capcut'}.contains(host) || token == null || token.isEmpty) return;
    final apiHost = defaultTargetPlatform == TargetPlatform.android ? '10.0.2.2' : '127.0.0.1';
    try {
      final uri = Uri.http('$apiHost:49152', '/api/bridge', {'bridge': host, 'bridge_token': token});
      final response = await http.get(uri).timeout(const Duration(seconds: 2));
      if (response.statusCode == 200) {
        final data = jsonDecode(response.body) as Map<String, dynamic>;
        if (data['active'] == true && data['session_id'] is String && mounted) {
          setState(() {
            bridgeActive = true;
            bridgeSessionId = data['session_id'] as String;
            bridgeTracks = (data['available_tracks'] as List<dynamic>).cast<String>();
            if (!bridgeTracks.contains(selectedTrack)) selectedTrack = bridgeTracks.first;
          });
        }
      }
    } catch (_) { /* Fail closed: no bridge controls without backend verification. */ }
  }
  final promptController = TextEditingController();

  @override
  void dispose() {
    _promoTimer?.cancel();
    _promoHideTimer?.cancel();
    promptController.dispose();
    stopEmbeddedBackendIfOwned();
    super.dispose();
  }

  void showNotice(String message) => setState(() => notice = message);

  Future<void> pickImage() async {
    final result = await FilePicker.platform.pickFiles(type: FileType.custom, allowedExtensions: ['png', 'jpg', 'jpeg', 'webp'], withData: true);
    if (result == null || result.files.isEmpty) return;
    final file = result.files.first;
    if (file.size > 25 * 1024 * 1024) return showNotice('Image must be 25 MB or smaller.');
    setState(() { imageFile = file; imageOutput = null; notice = 'Image selected and ready for local ONNX processing.'; });
  }

  Future<void> pickVideo() async {
    final result = await FilePicker.platform.pickFiles(type: FileType.custom, allowedExtensions: ['mp4', 'mov', 'webm'], withData: true);
    if (result == null || result.files.isEmpty) return;
    final file = result.files.first;
    if (file.size >= 50 * 1024 * 1024) { setState(() { videoFile = null; videoValidated = false; notice = 'Video must be smaller than 50 MB. Files at exactly 50 MB are rejected.'; }); return; }
    setState(() { videoFile = file; videoValidated = false; notice = 'Video selected and below the strict 50 MB limit.'; });
  }

  Future<void> pickReferences() async {
    final result = await FilePicker.platform.pickFiles(type: FileType.image, allowMultiple: true, withData: true);
    if (result == null) return;
    if (result.files.length > 4) return showNotice('Select up to four reference images.');
    setState(() { references = result.files; notice = '${references.length} reference image(s) selected.'; });
  }

  String get _apiHost => defaultTargetPlatform == TargetPlatform.android ? '10.0.2.2' : '127.0.0.1';
  Uri _apiUri(String path) => Uri.http('$_apiHost:49152', path);

  Future<void> processImage() async {
    if (imageFile == null) return showNotice('Choose an image first.');
    final bytes = imageFile!.bytes;
    if (bytes == null || bytes.isEmpty) return showNotice('The selected image could not be read. Please choose it again.');
    setState(() {
      isProcessing = true;
      activeLoadingWorkspace = 0;
      notice = imageQuality == 'Upscale / Clean' ? 'Running local cutout & Upscale / Clean…' : 'Running local ONNX cutout…';
    });
    final (selEngine, selSub) = _currentSelectionFor('image', imageQuality);
    try {
      final request = http.MultipartRequest('POST', _apiUri('/api/cutout'));
      request.fields['quality'] = imageQuality;
      request.fields['backdrop'] = imageBackdrop;
      request.fields['engine'] = selEngine.isNotEmpty ? selEngine : (imageQuality == 'Fast' ? 'Groq' : 'Bria');
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      request.files.add(http.MultipartFile.fromBytes('file', bytes, filename: imageFile!.name));
      final streamed = await request.send().timeout(const Duration(minutes: 5));
      final response = await http.Response.fromStream(streamed);
      if (response.statusCode != 200) {
        final detail = (jsonDecode(response.body) as Map<String, dynamic>)['detail'];
        throw Exception(detail ?? 'Cutout failed (${response.statusCode}).');
      }
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      final download = await http.get(_apiUri(data['download'] as String)).timeout(const Duration(minutes: 2));
      if (download.statusCode != 200) throw Exception('Could not retrieve the processed PNG.');
      if (!mounted) return;
      final tier = (data['meta'] as Map<String, dynamic>?)?['tier'];
      setState(() {
        imageOutput = download.bodyBytes;
        imageRevealTick++;
        notice = imageQuality == 'Upscale / Clean'
            ? 'Upscale / Clean completed${tier != null ? ' ($tier)' : ''}.'
            : 'Background removed successfully${tier != null ? ' ($tier)' : ''}.';
      });
      unawaited(_syncAvailableModels());
    } catch (error) {
      if (mounted) showNotice('Image processing failed: $error');
    } finally { if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; }); }
  }

  Future<void> downloadImage() async {
    if (imageOutput == null) return showNotice('No processed PNG is available yet.');
    final path = await FilePicker.platform.saveFile(fileName: 'alphacut-cutout.png', bytes: imageOutput!, type: FileType.custom, allowedExtensions: ['png']);
    if (path != null && mounted) showNotice('PNG saved.');
  }

  Future<void> validateVideo() async {
    if (videoFile == null) return showNotice('Choose a video smaller than 50 MB.');
    if (videoFile!.size >= 50 * 1024 * 1024) return showNotice('Video must be smaller than 50 MB.');
    final bytes = videoFile!.bytes;
    if (bytes == null || bytes.isEmpty) return showNotice('The selected video could not be read. Please choose it again.');
    setState(() { isProcessing = true; activeLoadingWorkspace = 1; notice = 'Validating video…'; });
    final (selEngine, selSub) = _currentSelectionFor('video', videoQuality);
    try {
      final request = http.MultipartRequest('POST', _apiUri('/api/video/validate'));
      request.fields['quality'] = videoQuality;
      request.fields['engine'] = selEngine.isNotEmpty ? selEngine : (videoQuality == 'Fast' ? 'Groq' : 'Bria');
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      request.files.add(http.MultipartFile.fromBytes('file', bytes, filename: videoFile!.name));
      final streamed = await request.send().timeout(const Duration(minutes: 2));
      final response = await http.Response.fromStream(streamed);
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      if (response.statusCode != 200) throw Exception(data['detail'] ?? 'Video validation failed.');
      if (mounted) setState(() { videoValidated = true; videoRevealTick++; notice = (data['message'] as String?) ?? 'Video validated.'; });
    } catch (error) { if (mounted) showNotice('Video validation failed: $error'); }
    finally { if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; }); }
  }

  Future<void> runAI() async {
    final prompt = promptController.text.trim();
    final isEnhance = selectedTool == 'Upscale & Enhance';
    if (prompt.isEmpty && references.isEmpty) return showNotice('Enter a creative direction or upload a reference image first.');
    if (references.length > 4) return showNotice('Use up to four reference images.');
    final (selProv, selSub) = _currentSelectionFor('ai', aiQuality);
    final chosenProv = selProv.isNotEmpty ? selProv : 'Auto';
    final targetDefault = aiQuality == 'Better' ? 'Bria AI' : 'Groq';
    setState(() {
      isProcessing = true;
      activeLoadingWorkspace = 2;
      notice = chosenProv == 'Auto'
          ? 'Smart routing ($aiQuality default: $targetDefault)…'
          : 'Running $aiQuality Mode via $chosenProv…';
    });
    try {
      final request = http.MultipartRequest('POST', _apiUri('/api/ai/run'));
      final fullPrompt = prompt.isEmpty
          ? (isEnhance ? 'Workflow: $selectedTool. Enhance detail clarity cleanly.' : 'Workflow: $selectedTool. Cutout and refine subject cleanly.')
          : '$prompt\nWorkflow: $selectedTool. Camera: $camera. Look: $look.';
      request.fields.addAll({'provider': chosenProv, 'mode': aiQuality, 'workflow': selectedTool, 'look': look, 'prompt': fullPrompt});
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      for (final ref in references) {
        final bytes = ref.bytes;
        if (bytes == null) throw Exception('A reference image could not be read.');
        request.files.add(http.MultipartFile.fromBytes('references', bytes, filename: ref.name));
      }
      final streamed = await request.send().timeout(const Duration(minutes: 3));
      final response = await http.Response.fromStream(streamed);
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      if (response.statusCode != 200) throw Exception(data['detail'] ?? 'AI provider unavailable.');
      Uint8List? downloadedBytes;
      final dlPath = data['download'] as String?;
      if (dlPath != null && dlPath.startsWith('/')) {
        final previewUri = _apiUri(dlPath).replace(queryParameters: {'preview': '1'});
        final dlResp = await http.get(previewUri).timeout(const Duration(minutes: 2));
        if (dlResp.statusCode == 200) downloadedBytes = dlResp.bodyBytes;
      }
      if (mounted) {
        setState(() {
          if (downloadedBytes != null) {
            aiOutput = downloadedBytes;
            aiOutputFilename = data['filename'] as String?;
            aiRevealTick++;
          }
          notice = (data['status'] as String?) ?? 'AI request completed.';
        });
      }
    } catch (error) { if (mounted) showNotice('$error'); }
    finally { if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; }); }
  }

  Future<void> downloadAI() async {
    if (aiOutput == null) return showNotice('No AI output is available yet.');
    final path = await FilePicker.platform.saveFile(fileName: 'alphacut-ai-result.png', bytes: aiOutput!, type: FileType.custom, allowedExtensions: ['png']);
    if (path != null) {
      if (aiOutputFilename != null) {
        try {
          await http.post(_apiUri('/api/storage/downloaded'), body: {'identifier': aiOutputFilename!}).timeout(const Duration(seconds: 3));
        } catch (_) {}
      }
      if (mounted) showNotice('AI output saved.');
    }
  }

  Future<void> insertToTimeline() async {
    if (!bridgeActive || bridgeSessionId == null) return showNotice('A verified NLE bridge session is required.');
    if (imageOutput == null) return showNotice('Process an image before inserting it into the timeline.');
    final params = Uri.base.queryParameters;
    try {
      final uri = Uri.http('$_apiHost:49152', '/api/nle/insert', {'bridge': params['bridge'] ?? '', 'bridge_token': params['bridge_token'] ?? ''});
      final request = http.MultipartRequest('POST', uri);
      request.headers['X-Bridge-Session'] = bridgeSessionId!;
      request.fields['track'] = selectedTrack;
      request.files.add(http.MultipartFile.fromBytes('asset', imageOutput!, filename: 'alphacut-cutout.png'));
      final streamed = await request.send().timeout(const Duration(minutes: 2));
      final response = await http.Response.fromStream(streamed);
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      if (response.statusCode != 200) throw Exception(data['detail'] ?? 'Timeline insertion unavailable.');
      showNotice(data['message'] ?? 'Inserted to timeline.');
    } catch (error) { if (mounted) showNotice('$error'); }
  }

  Future<void> openInstagram() async {
    final uri = Uri.parse('https://instagram.com/maisaifulhoon');
    if (!await launchUrl(uri, mode: LaunchMode.externalApplication)) showNotice('Could not open Instagram on this device.');
  }

  @override
  Widget build(BuildContext context) {
    final width = MediaQuery.sizeOf(context).width;
    final compact = width < 760;
    return _PointerRippleOverlayHost(
      child: Scaffold(
        body: SafeArea(
          child: Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 1440),
              child: Padding(
                padding: EdgeInsets.symmetric(horizontal: compact ? 16 : 42),
                child: Column(children: [
                  _topBar(compact),
                  Expanded(child: ListView(padding: const EdgeInsets.only(top: 38, bottom: 24), children: [
                    _hero(compact),
                    if (updateInfo?['available'] == true) ...[
                      const SizedBox(height: 14),
                      _updateAvailableBanner(),
                    ],
                    const SizedBox(height: 28),
                    _modeSwitcher(compact),
                    const SizedBox(height: 22),
                    if (mode == 0) _imageWorkspace(compact),
                    if (mode == 1) _videoWorkspace(compact),
                    if (mode == 2) _aiWorkspace(compact),
                    if (notice != null) Padding(padding: const EdgeInsets.only(top: 14), child: _notice(notice!)),
                  ])),
                  _footer(compact),
                ]),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _topBar(bool compact) => SizedBox(
    height: 70,
    child: Row(children: [
      Expanded(
        child: Align(
          alignment: Alignment.centerLeft,
          child: OutlinedButton.icon(
            onPressed: widget.onCycleTheme,
            icon: const Icon(Icons.palette_outlined, size: 15),
            label: Text(widget.theme.name, style: StudioTheme.textStyle(fontSize: compact ? 11 : 12, fontWeight: FontWeight.w600)),
          ),
        ),
      ),
      if (bridgeActive)
        Tooltip(
          message: 'Connected NLE plugin',
          child: IconButton(
            onPressed: _openStudioMenu,
            icon: Icon(Icons.extension_outlined, size: 18, color: Theme.of(context).colorScheme.primary),
            style: IconButton.styleFrom(
              backgroundColor: Theme.of(context).colorScheme.primary.withValues(alpha: 0.12),
              side: BorderSide(color: Theme.of(context).colorScheme.primary.withValues(alpha: 0.4)),
              shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
            ),
          ),
        ),
      Expanded(
        child: Align(
          alignment: Alignment.centerRight,
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Flexible(
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: TextButton(
                  onPressed: openInstagram,
                  child: Text('Follow @maisaifulhoon  ↗', style: StudioTheme.textStyle(fontSize: compact ? 11 : 12, fontWeight: FontWeight.w600)),
                ),
              ),
            ),
            const SizedBox(width: 2),
            IconButton(
              tooltip: 'Studio menu',
              onPressed: _openStudioMenu,
              icon: const Icon(Icons.more_vert, size: 19),
              style: IconButton.styleFrom(
                shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
              ),
            ),
          ]),
        ),
      ),
    ]),
  );

  Widget _updateAvailableBanner() {
    final latest = (updateInfo?['latest_version'] as String?) ?? '';
    final asset = (updateInfo?['asset'] as Map<String, dynamic>?) ?? const {};
    final assetName = (asset['name'] as String?) ?? 'release package';
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      decoration: BoxDecoration(
        color: const Color(0xEC171717),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: const Color(0x6612F1A8)),
      ),
      child: Row(children: [
        const Icon(Icons.system_update_alt, size: 17, color: Color(0xFF12F1A8)),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(
              'Update available: v$latest · $assetName',
              style: StudioTheme.textStyle(fontSize: 11.5, fontWeight: FontWeight.w600, color: const Color(0xFFE8FFF7)),
            ),
            Text(
              'API keys stay preserved in OS app-data.',
              style: StudioTheme.textStyle(fontSize: 10, color: const Color(0xFF929292)),
            ),
          ]),
        ),
        const SizedBox(width: 10),
        FilledButton(
          onPressed: applyingUpdate ? null : _applyAppUpdate,
          style: FilledButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8)),
          child: Text(applyingUpdate ? 'Updating…' : 'Update Now', style: const TextStyle(fontSize: 11)),
        ),
      ]),
    );
  }

  Widget _bridgeControlsBar() => Container(
    margin: const EdgeInsets.only(top: 8),
    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
    decoration: BoxDecoration(
      color: const Color(0xFF181818),
      borderRadius: BorderRadius.circular(12),
      border: Border.all(color: Theme.of(context).colorScheme.primary.withValues(alpha: 0.28)),
    ),
    child: Row(mainAxisSize: MainAxisSize.min, children: [
      DropdownButton<String>(
        value: selectedTrack,
        underline: const SizedBox(),
        items: bridgeTracks.map((track) => DropdownMenuItem(value: track, child: Text(track))).toList(),
        onChanged: (v) => setState(() => selectedTrack = v ?? bridgeTracks.first),
      ),
      const SizedBox(width: 10),
      FilledButton(onPressed: insertToTimeline, child: const Text('Insert to Timeline')),
    ]),
  );

  Widget _hero(bool compact) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    Row(children: [
      Container(width: 7, height: 7, decoration: BoxDecoration(color: Theme.of(context).colorScheme.primary, shape: BoxShape.circle)),
      const SizedBox(width: 8),
      Text('LOCAL-FIRST CREATIVE WORKSPACE', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10, fontWeight: FontWeight.w600, letterSpacing: 0.9)),
    ]),
    const SizedBox(height: 12),
    Text('Alphacut AI Studio.', style: StudioTheme.textStyle(fontSize: compact ? 36 : 56, height: 1.02, fontWeight: FontWeight.w700, letterSpacing: -1.8)),
    const SizedBox(height: 10),
    SizedBox(
      height: compact ? 42 : 36,
      child: Align(
        alignment: Alignment.centerLeft,
        child: IgnorePointer(
          ignoring: !_promoVisible,
          child: TweenAnimationBuilder<double>(
            tween: Tween<double>(begin: 8.0, end: _promoVisible ? 0.0 : 8.0),
            duration: const Duration(milliseconds: 520),
            curve: Curves.easeOutCubic,
            builder: (context, sigma, child) => ImageFiltered(
              imageFilter: ImageFilter.blur(sigmaX: sigma, sigmaY: sigma),
              child: child,
            ),
            child: AnimatedOpacity(
              opacity: _promoVisible ? 1 : 0,
              duration: const Duration(milliseconds: 520),
              curve: Curves.easeOutCubic,
              child: AnimatedSlide(
                offset: _promoVisible ? Offset.zero : const Offset(0, -0.15),
                duration: const Duration(milliseconds: 520),
                curve: Curves.easeOutCubic,
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(999),
                    border: Border.all(color: Theme.of(context).colorScheme.primary.withValues(alpha: 0.36)),
                    gradient: LinearGradient(colors: [Theme.of(context).colorScheme.primary.withValues(alpha: 0.14), const Color(0xFF161616)]),
                  ),
                  child: Row(mainAxisSize: MainAxisSize.min, children: [
                    Icon(Icons.extension_outlined, size: 14, color: Theme.of(context).colorScheme.primary),
                    const SizedBox(width: 8),
                    Flexible(
                      child: Text(
                        _promoSlide == 0
                            ? 'NVIDIA Local GPU · Bolt-E4B & Nano-VL-8B ($nvInstalledCount / 2)'
                            : 'Install DaVinci Resolve | Premiere Pro | After Effects | CapCut - plugin',
                        overflow: TextOverflow.ellipsis,
                        style: StudioTheme.textStyle(color: const Color(0xFFF2F2F2), fontSize: compact ? 10 : 11, fontWeight: FontWeight.w500),
                      ),
                    ),
                  ]),
                ),
              ),
            ),
          ),
        ),
      ),
    ),
    const SizedBox(height: 10),
    Text.rich(
      TextSpan(children: [
        const TextSpan(text: 'Make the subject '),
        TextSpan(text: 'the whole story.', style: TextStyle(color: Theme.of(context).colorScheme.primary)),
      ]),
      style: StudioTheme.textStyle(fontSize: compact ? 22 : 34, height: 1.08, fontWeight: FontWeight.w700, letterSpacing: -1.1),
    ),
    const SizedBox(height: 8),
    Text('Precision cutouts. Cinematic edits. One focused workspace.', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 13)),
  ]);

  Widget _modeSwitcher(bool compact) => SingleChildScrollView(scrollDirection: Axis.horizontal, child: Row(children: [
    _modeButton(0, '01', 'Image Background Remove', compact), _modeButton(1, '02', 'Video', compact), _modeButton(2, '03', 'AI Mode', compact),
  ]));
  Widget _modeButton(int index, String number, String title, bool compact) => Padding(
    padding: const EdgeInsets.only(right: 8),
    child: ChoiceChip(
      label: compact
          ? Text(title)
          : Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  number,
                  style: StudioTheme.textStyle(
                    fontSize: 10,
                    fontWeight: FontWeight.w600,
                    color: mode == index ? Theme.of(context).colorScheme.primary : const Color(0xFF777777),
                  ),
                ),
                const SizedBox(width: 8),
                Text(title),
              ],
            ),
      selected: mode == index,
      onSelected: (_) => setState(() {
        mode = index;
        notice = null;
      }),
      showCheckmark: false,
    ),
  );

  Widget _sectionTitle(String kicker, String title, String tag) => Padding(padding: const EdgeInsets.only(bottom: 16), child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [Text(kicker, style: const TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.2)), const SizedBox(height: 5), Text(title, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w700, letterSpacing: -.7))])), Text(tag, style: TextStyle(color: Theme.of(context).colorScheme.primary, fontSize: 9, letterSpacing: .8))]));

  List<Map<String, dynamic>> _availableProvidersFor(String section, String quality) {
    final raw = availableModelsData?['sections']?[section]?[quality]?['providers'];
    if (raw is! List) return const [];
    return raw.whereType<Map<String, dynamic>>().where((p) => internetConnected || p['source'] == 'local').toList();
  }

  Map<String, dynamic>? _resolveSelectedProvider(String section, String quality, String currentId) {
    final providers = _availableProvidersFor(section, quality);
    if (providers.isEmpty) return null;
    for (final p in providers) {
      if (p['id'] == currentId) return p;
    }
    final defId = availableModelsData?['sections']?[section]?[quality]?['default'] as String?;
    if (defId != null) {
      for (final p in providers) {
        if (p['id'] == defId) return p;
      }
    }
    return providers.first;
  }

  Map<String, dynamic>? _resolveSelectedSubModel(Map<String, dynamic>? prov, String currentSubId) {
    if (prov == null) return null;
    final rawSubs = prov['sub_models'];
    if (rawSubs is! List) return null;
    final subs = rawSubs.whereType<Map<String, dynamic>>().toList();
    if (subs.isEmpty) return null;
    for (final s in subs) {
      if (s['id'] == currentSubId) return s;
    }
    for (final s in subs) {
      if (s['default'] == true) return s;
    }
    return subs.first;
  }

  (String, String) _currentSelectionFor(String section, String quality) {
    final rawProv = section == 'ai' ? provider : (section == 'video' ? videoEngine : imageEngine);
    final rawSub = section == 'ai' ? aiSubModel : (section == 'video' ? videoSubModel : imageSubModel);
    final prov = _resolveSelectedProvider(section, quality, rawProv);
    final sub = _resolveSelectedSubModel(prov, rawSub);
    return ((prov?['id'] as String?) ?? '', (sub?['id'] as String?) ?? '');
  }

  void _applyModelSelection(String section, String provId, String subId) {
    setState(() {
      if (section == 'ai') {
        provider = provId;
        aiSubModel = subId;
      } else if (section == 'video') {
        videoEngine = provId;
        videoSubModel = subId;
      } else {
        imageEngine = provId;
        imageSubModel = subId;
      }
    });
  }

  Future<void> _openModelSelectorSheet(String section, String quality) async {
    await showDialog<void>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) {
          final providers = _availableProvidersFor(section, quality);
          final (selProvId, selSubId) = _currentSelectionFor(section, quality);
          final activeProv = _resolveSelectedProvider(section, quality, selProvId);
          final subs = ((activeProv?['sub_models'] as List?) ?? const []).whereType<Map<String, dynamic>>().toList();
          return Dialog(
            backgroundColor: const Color(0xF5171717),
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(14),
              side: const BorderSide(color: Color(0x24FFFFFF)),
            ),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Row(children: [
                    Flexible(
                      child: Text(
                        'AVAILABLE MODELS',
                        overflow: TextOverflow.ellipsis,
                        style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10, fontWeight: FontWeight.w700, letterSpacing: 1.0),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                      decoration: BoxDecoration(
                        color: providers.isEmpty ? const Color(0x0DFFFFFF) : const Color(0x1F12F1A8),
                        borderRadius: BorderRadius.circular(999),
                        border: Border.all(color: providers.isEmpty ? const Color(0x22FFFFFF) : const Color(0x4712F1A8)),
                      ),
                      child: Text(
                        '${providers.length} READY',
                        style: StudioTheme.textStyle(fontSize: 9, fontWeight: FontWeight.w700, color: providers.isEmpty ? const Color(0xFF929292) : const Color(0xFF12F1A8)),
                      ),
                    ),
                    const Spacer(),
                    IconButton(
                      tooltip: 'Sync Models',
                      visualDensity: VisualDensity.compact,
                      constraints: const BoxConstraints(minWidth: 32, minHeight: 32),
                      padding: const EdgeInsets.all(6),
                      onPressed: syncingModels
                          ? null
                          : () async {
                              await _syncAvailableModels(forceLive: true, showFeedback: true);
                              if (ctx.mounted) setModalState(() {});
                            },
                      icon: syncingModels
                          ? const SizedBox(width: 15, height: 15, child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF12F1A8)))
                          : const Icon(Icons.refresh, size: 17, color: Color(0xFF12F1A8)),
                    ),
                    IconButton(
                      tooltip: 'Close',
                      visualDensity: VisualDensity.compact,
                      constraints: const BoxConstraints(minWidth: 32, minHeight: 32),
                      padding: const EdgeInsets.all(6),
                      onPressed: () => Navigator.of(ctx).pop(),
                      icon: const Icon(Icons.close, size: 17),
                    ),
                  ]),
                  const Divider(height: 18, color: Color(0x1FFFFFFF)),
                  if (providers.isEmpty)
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(14),
                      decoration: BoxDecoration(
                        color: const Color(0xFF131313),
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(color: const Color(0x28FFFFFF)),
                      ),
                      child: Text(
                        'Add an API key or install a local model to unlock models',
                        textAlign: TextAlign.center,
                        style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 11.5),
                      ),
                    )
                  else ...[
                    Text('AVAILABLE PROVIDERS', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, letterSpacing: 1.0)),
                    const SizedBox(height: 7),
                    Wrap(
                      spacing: 6,
                      runSpacing: 6,
                      children: providers.map((p) {
                        final id = (p['id'] as String?) ?? '';
                        final selected = id == activeProv?['id'];
                        return ChoiceChip(
                          label: Text(p['default'] == true ? '$id · Default' : id, style: const TextStyle(fontSize: 10.5)),
                          selected: selected,
                          selectedColor: const Color(0x2412F1A8),
                          side: BorderSide(color: selected ? const Color(0xFF12F1A8) : const Color(0x28FFFFFF)),
                          showCheckmark: false,
                          onSelected: (_) {
                            final nextSub = _resolveSelectedSubModel(p, '');
                            _applyModelSelection(section, id, (nextSub?['id'] as String?) ?? '');
                            setModalState(() {});
                          },
                        );
                      }).toList(),
                    ),
                    if (subs.isNotEmpty) ...[
                      const SizedBox(height: 12),
                      Text('${((activeProv?['label'] as String?) ?? '').toUpperCase()} SUB-MODELS', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, letterSpacing: 1.0)),
                      const SizedBox(height: 7),
                      ConstrainedBox(
                        constraints: const BoxConstraints(maxHeight: 190),
                        child: SingleChildScrollView(
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: subs.map((s) {
                              final sId = (s['id'] as String?) ?? '';
                              final sLabel = (s['label'] as String?) ?? sId;
                              final sRole = (s['role'] as String?) ?? '';
                              final isSel = sId == selSubId;
                              return Padding(
                                padding: const EdgeInsets.only(bottom: 5),
                                child: InkWell(
                                  borderRadius: BorderRadius.circular(10),
                                  onTap: () {
                                    _applyModelSelection(section, (activeProv?['id'] as String?) ?? '', sId);
                                    Navigator.of(ctx).pop();
                                  },
                                  child: Container(
                                    width: double.infinity,
                                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                                    decoration: BoxDecoration(
                                      color: isSel ? const Color(0x1A12F1A8) : const Color(0x0AFFFFFF),
                                      borderRadius: BorderRadius.circular(10),
                                      border: Border.all(color: isSel ? const Color(0xAA12F1A8) : const Color(0x1FFFFFFF)),
                                    ),
                                    child: Row(children: [
                                      Expanded(
                                        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                                          Text(sLabel, overflow: TextOverflow.ellipsis, style: StudioTheme.textStyle(fontSize: 11, fontWeight: FontWeight.w600)),
                                          if (sRole.isNotEmpty) Text(sRole, style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9.5)),
                                        ]),
                                      ),
                                      Container(
                                        width: 7,
                                        height: 7,
                                        decoration: BoxDecoration(
                                          shape: BoxShape.circle,
                                          color: isSel ? const Color(0xFF12F1A8) : const Color(0xFF6B7280),
                                        ),
                                      ),
                                    ]),
                                  ),
                                ),
                              );
                            }).toList(),
                          ),
                        ),
                      ),
                    ],
                  ],
                ]),
              ),
            ),
          );
        },
      ),
    );
  }

  Widget _compactModelSelectorButton(String section, String quality, String labelTitle) {
    final (provId, subId) = _currentSelectionFor(section, quality);
    final prov = _resolveSelectedProvider(section, quality, provId);
    final sub = _resolveSelectedSubModel(prov, subId);
    final ready = prov != null;
    final buttonText = ready
        ? '${prov['label']}${sub != null ? ' · ${sub['label']}' : ''}'
        : 'No models ready';
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(labelTitle, style: const TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)),
      const SizedBox(height: 7),
      InkWell(
        borderRadius: BorderRadius.circular(10),
        onTap: () => _openModelSelectorSheet(section, quality),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          decoration: BoxDecoration(
            color: const Color(0xEB171717),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: ready ? const Color(0x5512F1A8) : const Color(0x24FFFFFF)),
          ),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Container(
              width: 7,
              height: 7,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: ready ? const Color(0xFF12F1A8) : const Color(0xFF6B7280),
              ),
            ),
            const SizedBox(width: 8),
            Flexible(child: Text(buttonText, overflow: TextOverflow.ellipsis, style: StudioTheme.textStyle(fontSize: 11.5, fontWeight: FontWeight.w600))),
            const SizedBox(width: 8),
            const Icon(Icons.keyboard_arrow_down, size: 15, color: Color(0xFF929292)),
          ]),
        ),
      ),
    ]);
  }

  Widget _imageWorkspace(bool compact) {
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    _sectionTitle('IMAGE WORKSPACE', 'Background removal', '●  ON-DEVICE READY'),
    _choiceRow('PROCESSING', ['Fast', 'Better', 'Upscale / Clean'], imageQuality, (v) => setState(() {
      imageQuality = v;
      imageEngine = '';
      imageSubModel = '';
    }), compact),
    const SizedBox(height: 12),
    _choiceRow('BACKDROP', ['Alpha', 'Green', 'White', 'Black'], imageBackdrop, (v) => setState(() => imageBackdrop = v), compact),
    const SizedBox(height: 12),
    _compactModelSelectorButton('image', imageQuality, 'MODEL'),
    const SizedBox(height: 14),
    _responsivePair(compact, _uploadPanel('IMAGE INPUT', imageFile?.name ?? 'Drop your image here', 'png · jpg · webp · video', 'MAX 25 MB', pickImage), _previewPanel('CANVAS PREVIEW', 'Before / After', imageFile == null ? 'Upload an image to preview your cutout' : (imageOutput == null ? 'Original loaded · ready to process' : 'Background removed'), imageAspect, (v) => setState(() => imageAspect = v), beforeBytes: imageFile?.bytes, previewBytes: imageOutput, backdrop: imageBackdrop, isLoading: isProcessing && activeLoadingWorkspace == 0, loadingCaption: imageQuality == 'Upscale / Clean' ? 'Enhancing & removing background…' : 'Processing frame…', revealTick: imageRevealTick)),
    const SizedBox(height: 14),
    _actionRow(compact, 'Remove Background', 'Download PNG', processImage, downloadImage, secondaryEnabled: imageOutput != null),
  ]);
  }

  Widget _videoWorkspace(bool compact) {
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    _sectionTitle('VIDEO WORKSPACE', 'Motion cutout', '●  STRICTLY UNDER 50 MB'),
    _choiceRow('PROCESSING', ['Fast', 'Better', 'Upscale / Clean'], videoQuality, (v) => setState(() {
      videoQuality = v;
      videoEngine = '';
      videoSubModel = '';
    }), compact),
    const SizedBox(height: 12),
    _choiceRow('BACKDROP', ['Alpha', 'Green', 'White', 'Black'], videoBackdrop, (v) => setState(() => videoBackdrop = v), compact),
    const SizedBox(height: 12),
    _compactModelSelectorButton('video', videoQuality, 'MODEL'),
    const SizedBox(height: 14),
    _responsivePair(compact, _uploadPanel('VIDEO INPUT', videoFile?.name ?? 'Drop your video here', 'png · jpg · webp · video', 'STRICTLY UNDER 50 MB', pickVideo), _previewPanel('VIDEO CANVAS', 'Before / After', videoFile == null ? 'Choose a clip under 50 MB' : (videoValidated ? 'Validated · frame matting not enabled' : 'Clip selected · ready to validate'), videoAspect, (v) => setState(() => videoAspect = v), video: true, backdrop: videoBackdrop, isLoading: isProcessing && activeLoadingWorkspace == 1, loadingCaption: videoQuality == 'Upscale / Clean' ? 'Enhancing video frame…' : 'Processing frame…', revealTick: videoRevealTick)),
    const SizedBox(height: 14),
    _actionRow(compact, 'Remove Background', 'Download Alpha', validateVideo, () => showNotice('Alpha video export is not implemented yet.'), secondaryEnabled: false),
  ]);
  }

  Widget _aiWorkspace(bool compact) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    _sectionTitle('AI CREATIVE WORKSPACE', 'Direct the next frame', '●  MULTI-PROVIDER'),
    _responsivePair(compact, _aiControls(), _previewPanel('CREATIVE CANVAS', 'Before / After', 'Your creative result will appear here', 'Original', (_) {}, tall: true, beforeBytes: references.isNotEmpty ? references.first.bytes : null, previewBytes: aiOutput, backdrop: 'Alpha', isLoading: isProcessing && activeLoadingWorkspace == 2, loadingCaption: 'Generating preview…', revealTick: aiRevealTick)),
    const SizedBox(height: 14),
    Align(
      alignment: Alignment.centerRight,
      child: OutlinedButton.icon(
        onPressed: aiOutput != null ? downloadAI : null,
        icon: const Icon(Icons.download_outlined, size: 16),
        label: const Text('Download PNG / Alpha'),
      ),
    ),
  ]);

  Widget _choiceRow(String label, List<String> options, String selected, ValueChanged<String> onSelected, bool compact) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [Text(label, style: const TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)), const SizedBox(height: 7), Wrap(spacing: 6, runSpacing: 6, children: options.map((value) => ChoiceChip(label: Text(value), selected: selected == value, onSelected: (_) => onSelected(value), showCheckmark: false)).toList())]);

  Widget _responsivePair(bool compact, Widget left, Widget right) => compact
      ? Column(children: [left, const SizedBox(height: 14), right])
      : IntrinsicHeight(
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(flex: 4, child: left),
              const SizedBox(width: 14),
              Expanded(flex: 6, child: right),
            ],
          ),
        );

  Widget _panel({required Widget child, double minHeight = 330}) => Container(constraints: BoxConstraints(minHeight: minHeight), padding: const EdgeInsets.all(18), decoration: BoxDecoration(color: const Color(0xFF181818), border: Border.all(color: const Color(0xFF303030)), borderRadius: BorderRadius.circular(16)), child: child);

  Widget _uploadPanel(String label, String title, String hint, String limitLabel, VoidCallback onTap) => _panel(child: InkWell(onTap: onTap, borderRadius: BorderRadius.circular(12), child: Container(width: double.infinity, padding: const EdgeInsets.all(14), decoration: BoxDecoration(border: Border.all(color: const Color(0xFF414141), style: BorderStyle.solid), borderRadius: BorderRadius.circular(12)), child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [Icon(Icons.file_upload_outlined, size: 38, color: Theme.of(context).colorScheme.primary), const SizedBox(height: 18), Text(title, textAlign: TextAlign.center, style: StudioTheme.textStyle(fontSize: 15, fontWeight: FontWeight.w600)), const SizedBox(height: 7), Text('Browse files from your device', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 12)), const SizedBox(height: 20), Text(hint, textAlign: TextAlign.center, style: StudioTheme.textStyle(color: const Color(0xFFD9D9D9), fontSize: 11, fontWeight: FontWeight.w500, letterSpacing: .3)), const SizedBox(height: 5), Text(limitLabel, textAlign: TextAlign.center, style: StudioTheme.textStyle(color: const Color(0xFF777777), fontSize: 10, fontWeight: FontWeight.w600, letterSpacing: .7)), const SizedBox(height: 12), Text(label, style: StudioTheme.textStyle(color: Theme.of(context).colorScheme.primary, fontSize: 10, fontWeight: FontWeight.w600, letterSpacing: 1.0))]))), minHeight: 330);

  Widget _previewPanel(
    String kicker,
    String title,
    String emptyText,
    String aspect,
    ValueChanged<String> onAspect, {
    bool video = false,
    bool tall = false,
    Uint8List? beforeBytes,
    Uint8List? previewBytes,
    String backdrop = 'Alpha',
    bool isLoading = false,
    String loadingCaption = 'Processing frame…',
    int revealTick = 0,
  }) =>
      _panel(
        minHeight: tall ? 490 : 330,
        child: _PreviewStageCard(
          kicker: kicker,
          title: title,
          emptyText: emptyText,
          aspect: aspect,
          onAspect: onAspect,
          video: video,
          tall: tall,
          beforeBytes: beforeBytes,
          previewBytes: previewBytes,
          backdrop: backdrop,
          isLoading: isLoading,
          loadingCaption: loadingCaption,
          revealTick: revealTick,
        ),
      );

  Widget _actionRow(bool compact, String primary, String secondary, VoidCallback onPrimary, VoidCallback onSecondary, {bool secondaryEnabled = true}) => Wrap(alignment: WrapAlignment.spaceBetween, runSpacing: 10, spacing: 10, children: [FilledButton.icon(onPressed: isProcessing ? null : onPrimary, icon: const Icon(Icons.auto_awesome, size: 16), label: Text(primary)), OutlinedButton.icon(onPressed: secondaryEnabled ? onSecondary : null, icon: const Icon(Icons.download_outlined, size: 16), label: Text(secondary))]);

  Widget _aiControls() {
    return _panel(minHeight: 490, child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      const Text('CHOOSE A WORKFLOW', style: TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)),
      const SizedBox(height: 10),
      Wrap(spacing: 6, runSpacing: 6, children: ['Generate & Motion','Smart Edit & Multi-Ref','Erase & Relight','Upscale & Enhance','Creator / Product Studio'].map((v) => ChoiceChip(label: Text(v, style: const TextStyle(fontSize: 10)), selected: selectedTool == v, onSelected: (_) => setState(() => selectedTool = v), showCheckmark: false)).toList()),
      const SizedBox(height: 16),
      _compactModelSelectorButton('ai', aiQuality, 'MODEL'),
      const SizedBox(height: 10),
      _choiceRow('QUALITY', ['Fast','Better'], aiQuality, (v) => setState(() {
        aiQuality = v;
        provider = '';
        aiSubModel = '';
      }), false),
      const SizedBox(height: 14),
      const Text('CREATIVE DIRECTION', style: TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)),
      const SizedBox(height: 8),
      TextField(controller: promptController, maxLines: 3, decoration: const InputDecoration(hintText: 'Describe the subject, scene, lighting, motion and mood…')),
      const SizedBox(height: 14),
      _choiceRow('CAMERA MOVEMENT', ['Dolly','Zoom','Orbit','Tracking','Crane','FPV'], camera, (v) => setState(() => camera = v), false),
      const SizedBox(height: 12),
      _choiceRow('VISUAL LOOK', ['kodak_film','hard_flash','hazy_dreamy','rough_realism'], look, (v) => setState(() => look = v), false),
      const SizedBox(height: 14),
      Row(children: [Expanded(child: Text('Reference images  ${references.length}/4', style: const TextStyle(fontSize: 10))), TextButton.icon(onPressed: pickReferences, icon: const Icon(Icons.add, size: 15), label: const Text('Add references'))]),
      const SizedBox(height: 12),
      SizedBox(width: double.infinity, child: FilledButton.icon(onPressed: isProcessing ? null : runAI, icon: const Icon(Icons.auto_awesome, size: 16), label: const Text('Run AI'))),
    ]));
  }

  Widget _nvidiaModelsCard({String hwSummary = '', VoidCallback? onAfterAction}) => Container(
    padding: const EdgeInsets.all(12),
    decoration: BoxDecoration(color: const Color(0xFF141414), border: Border.all(color: const Color(0xFF303030)), borderRadius: BorderRadius.circular(10)),
    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(child: Text('OFFLINE NVIDIA MODELS', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10, fontWeight: FontWeight.w600, letterSpacing: .9))),
        Text('$nvInstalledCount / 2', style: StudioTheme.textStyle(color: Theme.of(context).colorScheme.primary, fontSize: 11, fontWeight: FontWeight.w700)),
      ]),
      if (hwSummary.isNotEmpty) ...[
        const SizedBox(height: 4),
        Text(hwSummary, style: StudioTheme.textStyle(color: const Color(0xFF888888), fontSize: 10)),
      ],
      const SizedBox(height: 8),
      _nvidiaModelRow('nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B', nvBoltInstalled, 'Fast', onAfterAction: onAfterAction),
      const SizedBox(height: 6),
      _nvidiaModelRow('nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1', nvVlInstalled, 'Better', onAfterAction: onAfterAction),
    ]),
  );

  Widget _nvidiaModelRow(String modelId, bool installed, String role, {VoidCallback? onAfterAction}) => Row(children: [
    Expanded(
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(modelId.split('/').last, overflow: TextOverflow.ellipsis, style: StudioTheme.textStyle(fontSize: 11, fontWeight: FontWeight.w600)),
        Text('$role · ${installed ? (nvActiveModel == modelId ? 'Active locally' : 'Installed') : 'Not installed'}', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10)),
      ]),
    ),
    const SizedBox(width: 6),
    OutlinedButton(
      onPressed: () {
        onAfterAction?.call();
        _locateNvidiaModel(modelId);
      },
      style: OutlinedButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6), minimumSize: Size.zero),
      child: const Text('Locate', style: TextStyle(fontSize: 10)),
    ),
    const SizedBox(width: 6),
    OutlinedButton.icon(
      onPressed: (installed || nvDownloading)
          ? null
          : () {
              onAfterAction?.call();
              _openNvidiaConfirmDialog(modelId);
            },
      style: OutlinedButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6), minimumSize: Size.zero),
      icon: const Icon(Icons.download_outlined, size: 13),
      label: Text(installed ? 'Installed' : 'Download', style: const TextStyle(fontSize: 10)),
    ),
  ]);

  Widget _notice(String message) => Container(width: double.infinity, padding: const EdgeInsets.all(12), decoration: BoxDecoration(color: const Color(0xFF252525), border: Border.all(color: const Color(0xFF414141)), borderRadius: BorderRadius.circular(10)), child: Text(message, style: const TextStyle(color: Color(0xFFBEBEBE), fontSize: 11)));
  Widget _footer(bool compact) => Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Row(children: [const Text('ALPHACUT AI STUDIO · 0.3.0 beta', style: TextStyle(color: Color(0xFF777777), fontSize: 8, letterSpacing: 1)), const Spacer(), if (!compact) const Text('LOCAL-FIRST  ·  PRIVATE BY DEFAULT', style: TextStyle(color: Color(0xFF777777), fontSize: 8, letterSpacing: 1))]));
}

class _PreviewStageCard extends StatefulWidget {
  const _PreviewStageCard({
    required this.kicker,
    required this.title,
    required this.emptyText,
    required this.aspect,
    required this.onAspect,
    required this.video,
    required this.tall,
    required this.beforeBytes,
    required this.previewBytes,
    required this.backdrop,
    required this.isLoading,
    required this.loadingCaption,
    required this.revealTick,
  });

  final String kicker;
  final String title;
  final String emptyText;
  final String aspect;
  final ValueChanged<String> onAspect;
  final bool video;
  final bool tall;
  final Uint8List? beforeBytes;
  final Uint8List? previewBytes;
  final String backdrop;
  final bool isLoading;
  final String loadingCaption;
  final int revealTick;

  @override
  State<_PreviewStageCard> createState() => _PreviewStageCardState();
}

class _PreviewStageCardState extends State<_PreviewStageCard> with SingleTickerProviderStateMixin {
  double _split = 0.5;
  AnimationController? _sweepCtrl;

  bool get _hasComparison => widget.beforeBytes != null && widget.previewBytes != null;

  void _triggerAutoSweep() {
    if (!_hasComparison) return;
    _sweepCtrl?.dispose();
    final ctrl = AnimationController(vsync: this, duration: const Duration(milliseconds: 1650));
    final anim = TweenSequence<double>([
      TweenSequenceItem(tween: Tween(begin: _split, end: 0.12).chain(CurveTween(curve: Curves.easeInOutCubic)), weight: 34),
      TweenSequenceItem(tween: Tween(begin: 0.12, end: 0.88).chain(CurveTween(curve: Curves.easeInOutCubic)), weight: 38),
      TweenSequenceItem(tween: Tween(begin: 0.88, end: 0.50).chain(CurveTween(curve: Curves.easeInOutCubic)), weight: 28),
    ]).animate(ctrl);
    anim.addListener(() {
      if (mounted) setState(() => _split = anim.value);
    });
    _sweepCtrl = ctrl;
    ctrl.forward();
  }

  void _updateSplitFromDx(double dx, double width) {
    if (width <= 0) return;
    _sweepCtrl?.stop();
    setState(() => _split = (dx / width).clamp(0.0, 1.0));
  }

  @override
  void dispose() {
    _sweepCtrl?.dispose();
    super.dispose();
  }

  Color _backdropFill() {
    switch (widget.backdrop) {
      case 'Green':
        return const Color(0xFF00A94F);
      case 'White':
        return const Color(0xFFF4F4F4);
      case 'Black':
        return const Color(0xFF050505);
      default:
        return const Color(0xFF171717);
    }
  }

  Widget _badge(String text, {bool isAfter = false}) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
        decoration: BoxDecoration(
          color: const Color(0xBF0E1012),
          borderRadius: BorderRadius.circular(999),
          border: Border.all(color: isAfter ? const Color(0x6B12F1A8) : const Color(0x28FFFFFF)),
        ),
        child: Text(
          text,
          style: StudioTheme.textStyle(
            fontSize: 9,
            fontWeight: FontWeight.w700,
            letterSpacing: 0.9,
            color: isAfter ? const Color(0xFF12F1A8) : const Color(0xFFE6FDF4),
          ),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final stageHeight = widget.tall ? 340.0 : 190.0;
    final hasAfter = widget.previewBytes != null;
    final hasBefore = widget.beforeBytes != null;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(widget.kicker, style: const TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)),
            const SizedBox(height: 5),
            Text(widget.title, style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 13)),
          ]),
        ),
        DropdownButton<String>(
          value: widget.aspect,
          underline: const SizedBox(),
          items: const ['Original', '1:1', '16:9', '9:16', '4:5', '5:4']
              .map((v) => DropdownMenuItem(value: v, child: Text(v, style: const TextStyle(fontSize: 11))))
              .toList(),
          onChanged: (v) {
            if (v != null) widget.onAspect(v);
          },
        ),
      ]),
      SizedBox(
        height: stageHeight,
        child: Container(
          width: double.infinity,
          margin: const EdgeInsets.symmetric(vertical: 14),
          decoration: BoxDecoration(
            color: const Color(0xFF111111),
            borderRadius: BorderRadius.circular(11),
            border: Border.all(color: const Color(0xFF292929)),
          ),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(10),
            child: LayoutBuilder(builder: (context, constraints) {
              final w = constraints.maxWidth;
              return Stack(fit: StackFit.expand, children: [
                if (hasAfter && hasBefore)
                  GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTapDown: (d) => _updateSplitFromDx(d.localPosition.dx, w),
                    onHorizontalDragUpdate: (d) => _updateSplitFromDx(d.localPosition.dx, w),
                    child: Stack(fit: StackFit.expand, children: [
                      Image.memory(widget.beforeBytes!, fit: BoxFit.contain),
                      ClipRect(
                        clipper: _AfterRevealClipper(_split),
                        child: Container(
                          color: _backdropFill(),
                          child: Stack(fit: StackFit.expand, children: [
                            if (widget.backdrop == 'Alpha') const CustomPaint(painter: _CheckerPainter()),
                            Image.memory(widget.previewBytes!, fit: BoxFit.contain),
                          ]),
                        ),
                      ),
                      Positioned(top: 10, left: 10, child: _badge('BEFORE')),
                      Positioned(top: 10, right: 10, child: _badge('AFTER', isAfter: true)),
                      Positioned(
                        left: (_split * w) - 14,
                        top: 0,
                        bottom: 0,
                        width: 28,
                        child: Center(
                          child: Stack(alignment: Alignment.center, children: [
                            Container(
                              width: 2,
                              decoration: const BoxDecoration(
                                gradient: LinearGradient(
                                  begin: Alignment.topCenter,
                                  end: Alignment.bottomCenter,
                                  colors: [Color(0x0012F1A8), Color(0xFF12F1A8), Color(0xFF67E8F9), Color(0xFF12F1A8), Color(0x0012F1A8)],
                                ),
                                boxShadow: [BoxShadow(color: Color(0xAA12F1A8), blurRadius: 10)],
                              ),
                            ),
                            Container(
                              width: 28,
                              height: 28,
                              decoration: BoxDecoration(
                                shape: BoxShape.circle,
                                color: const Color(0xE60E1214),
                                border: Border.all(color: const Color(0xCC12F1A8)),
                                boxShadow: const [BoxShadow(color: Color(0x8812F1A8), blurRadius: 12)],
                              ),
                              child: const Icon(Icons.compare_arrows, size: 14, color: Color(0xFFE8FFF7)),
                            ),
                          ]),
                        ),
                      ),
                    ]),
                  )
                else if (hasAfter)
                  Container(
                    color: _backdropFill(),
                    child: Stack(fit: StackFit.expand, children: [
                      if (widget.backdrop == 'Alpha') const CustomPaint(painter: _CheckerPainter()),
                      Image.memory(widget.previewBytes!, fit: BoxFit.contain),
                    ]),
                  )
                else if (hasBefore)
                  Image.memory(widget.beforeBytes!, fit: BoxFit.contain)
                else
                  Center(
                    child: Column(mainAxisSize: MainAxisSize.min, children: [
                      Icon(widget.video ? Icons.play_circle_outline : Icons.image_outlined, color: Theme.of(context).colorScheme.primary, size: 30),
                      const SizedBox(height: 10),
                      Text(widget.emptyText, textAlign: TextAlign.center, style: const TextStyle(color: Color(0xFF929292), fontSize: 10)),
                    ]),
                  ),
                if (widget.revealTick > 0 && !widget.isLoading)
                  _RevealSweepOverlay(key: ValueKey('reveal_${widget.revealTick}')),
                if (widget.isLoading)
                  _WaterDropLoaderOverlay(caption: widget.loadingCaption),
              ]);
            }),
          ),
        ),
      ),
      Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
        const Text('LOCAL-FIRST', style: TextStyle(color: Color(0xFF777777), fontSize: 8, letterSpacing: 1)),
        if (_hasComparison)
          OutlinedButton.icon(
            onPressed: _sweepCtrl?.isAnimating == true ? null : _triggerAutoSweep,
            style: OutlinedButton.styleFrom(
              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
              minimumSize: Size.zero,
              side: const BorderSide(color: Color(0x5512F1A8)),
            ),
            icon: const Icon(Icons.auto_awesome_motion, size: 12, color: Color(0xFF12F1A8)),
            label: Text('Auto-Sweep', style: StudioTheme.textStyle(fontSize: 10, fontWeight: FontWeight.w600, color: const Color(0xFFB9FFE7))),
          )
        else
          const Text('PREVIEW', style: TextStyle(color: Color(0xFF777777), fontSize: 8, letterSpacing: 1)),
      ]),
    ]);
  }
}

class _AfterRevealClipper extends CustomClipper<Rect> {
  const _AfterRevealClipper(this.split);
  final double split;
  @override
  Rect getClip(Size size) => Rect.fromLTRB((split * size.width).clamp(0.0, size.width), 0, size.width, size.height);
  @override
  bool shouldReclip(_AfterRevealClipper oldClipper) => oldClipper.split != split;
}

class _CheckerPainter extends CustomPainter {
  const _CheckerPainter();
  @override
  void paint(Canvas canvas, Size size) {
    const cell = 11.0;
    final light = Paint()..color = const Color(0xFF262626);
    for (double y = 0; y < size.height; y += cell) {
      for (double x = 0; x < size.width; x += cell) {
        if (((x ~/ cell) + (y ~/ cell)).isEven) {
          canvas.drawRect(Rect.fromLTWH(x, y, cell, cell), light);
        }
      }
    }
  }

  @override
  bool shouldRepaint(_CheckerPainter oldDelegate) => false;
}

class _WaterDropLoaderOverlay extends StatefulWidget {
  const _WaterDropLoaderOverlay({required this.caption});
  final String caption;
  @override
  State<_WaterDropLoaderOverlay> createState() => _WaterDropLoaderOverlayState();
}

class _WaterDropLoaderOverlayState extends State<_WaterDropLoaderOverlay> with SingleTickerProviderStateMixin {
  late final AnimationController _controller = AnimationController(vsync: this, duration: const Duration(milliseconds: 1950))..repeat();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
        animation: _controller,
        builder: (context, _) {
          final t = _controller.value;
          final breathe = 0.88 + 0.28 * (0.5 - (t - 0.5).abs()) * 2;
          return ClipRect(
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
              child: Container(
                decoration: const BoxDecoration(
                  gradient: RadialGradient(
                    colors: [Color(0x2E12F1A8), Color(0x2022D3EE), Color(0x1E818CF8), Color(0xEC171717)],
                    stops: [0.0, 0.36, 0.65, 1.0],
                    radius: 0.92,
                  ),
                ),
                child: Stack(alignment: Alignment.center, children: [
                  Transform.scale(
                    scale: breathe,
                    child: Container(
                      width: 196,
                      height: 196,
                      decoration: const BoxDecoration(
                        shape: BoxShape.circle,
                        gradient: RadialGradient(colors: [Color(0x4812F1A8), Color(0x2622D3EE), Color(0x1C818CF8), Color(0x00171717)]),
                      ),
                    ),
                  ),
                  CustomPaint(size: const Size(140, 140), painter: _WaterDropPainter(t)),
                  Container(
                    width: 48,
                    height: 48,
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      color: const Color(0x16FFFFFF),
                      border: Border.all(color: const Color(0x36FFFFFF)),
                    ),
                  ),
                  Positioned(
                    bottom: 20,
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
                      decoration: BoxDecoration(
                        color: const Color(0xBA14181A),
                        borderRadius: BorderRadius.circular(999),
                        border: Border.all(color: const Color(0x24FFFFFF)),
                      ),
                      child: Text(widget.caption, style: StudioTheme.textStyle(fontSize: 10.5, fontWeight: FontWeight.w500, color: const Color(0xFFDCFFF5))),
                    ),
                  ),
                ]),
              ),
            ),
          );
        },
      );
}

class _WaterDropPainter extends CustomPainter {
  const _WaterDropPainter(this.progress);
  final double progress;

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    const waveColors = [Color(0xFF12F1A8), Color(0xFF22D3EE), Color(0xFF38BDF8), Color(0xFFA78BFA)];
    for (int i = 0; i < 4; i++) {
      final p = (progress + i / 4.0) % 1.0;
      final eased = Curves.easeOutCubic.transform(p);
      final radius = 14.0 + eased * 52.0;
      final opacity = (1.0 - eased).clamp(0.0, 1.0) * 0.85;
      final paint = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1.6
        ..color = waveColors[i].withValues(alpha: opacity);
      canvas.drawCircle(center, radius, paint);
    }

    // Lightweight deterministic micro-grain texture overlay over the ripple field.
    final grainPaint = Paint()..color = const Color(0x0BFFFFFF);
    for (int i = 0; i < 36; i++) {
      final gx = ((i * 37) % size.width.toInt()).toDouble();
      final gy = ((i * 53) % size.height.toInt()).toDouble();
      canvas.drawCircle(Offset(gx, gy), 0.7, grainPaint);
    }

    final dropYOffset = progress < 0.38
        ? -12.0 + Curves.easeIn.transform(progress / 0.38) * 14.0
        : 2.0 - Curves.easeOut.transform((progress - 0.38) / 0.62) * 12.0;
    final dropScaleY = progress >= 0.34 && progress <= 0.46 ? 0.85 : 1.04;
    canvas.save();
    canvas.translate(center.dx, center.dy + dropYOffset);
    canvas.scale(1.0, dropScaleY);
    final dropPath = Path()
      ..moveTo(0, -13)
      ..quadraticBezierTo(9, -2, 8, 5)
      ..arcToPoint(const Offset(-8, 5), radius: const Radius.circular(8))
      ..quadraticBezierTo(-9, -2, 0, -13)
      ..close();
    final dropPaint = Paint()
      ..shader = const LinearGradient(
        begin: Alignment.topLeft,
        end: Alignment.bottomRight,
        colors: [Color(0xFF67E8F9), Color(0xFF12F1A8), Color(0xFF818CF8)],
      ).createShader(const Rect.fromLTWH(-9, -13, 18, 26));
    canvas.drawPath(dropPath, dropPaint);
    canvas.restore();
  }

  @override
  bool shouldRepaint(_WaterDropPainter oldDelegate) => oldDelegate.progress != progress;
}

class _RevealSweepOverlay extends StatefulWidget {
  const _RevealSweepOverlay({super.key});
  @override
  State<_RevealSweepOverlay> createState() => _RevealSweepOverlayState();
}

class _RevealSweepOverlayState extends State<_RevealSweepOverlay> with SingleTickerProviderStateMixin {
  late final AnimationController _controller = AnimationController(vsync: this, duration: const Duration(milliseconds: 540))..forward();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => IgnorePointer(
        child: AnimatedBuilder(
          animation: _controller,
          builder: (context, _) {
            if (_controller.isCompleted) return const SizedBox.shrink();
            final t = Curves.easeOutCubic.transform(_controller.value);
            return FractionalTranslation(
              translation: Offset(-1.2 + t * 2.5, 0),
              child: Container(
                width: 110,
                decoration: const BoxDecoration(
                  gradient: LinearGradient(
                    colors: [Color(0x0012F1A8), Color(0x4D12F1A8), Color(0x3D67E8F9), Color(0x0022D3EE)],
                  ),
                ),
              ),
            );
          },
        ),
      );
}

class _PointerRippleOverlayHost extends StatefulWidget {
  const _PointerRippleOverlayHost({required this.child});
  final Widget child;
  @override
  State<_PointerRippleOverlayHost> createState() => _PointerRippleOverlayHostState();
}

class _PointerRippleOverlayHostState extends State<_PointerRippleOverlayHost> {
  Offset? _cursorPos;
  bool _auraVisible = false;
  Timer? _idleTimer;
  int _rippleSeed = 0;
  final List<(int, Offset)> _bursts = [];

  void _updateAura(Offset pos) {
    if (MediaQuery.maybeDisableAnimationsOf(context) ?? false) return;
    _idleTimer?.cancel();
    setState(() {
      _cursorPos = pos;
      _auraVisible = true;
    });
    _idleTimer = Timer(const Duration(milliseconds: 1200), () {
      if (mounted) setState(() => _auraVisible = false);
    });
  }

  void _spawnRipple(Offset pos) {
    if (MediaQuery.maybeDisableAnimationsOf(context) ?? false) return;
    _updateAura(pos);
    final id = ++_rippleSeed;
    setState(() {
      if (_bursts.length >= 6) _bursts.removeAt(0);
      _bursts.add((id, pos));
    });
  }

  @override
  void dispose() {
    _idleTimer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Listener(
        behavior: HitTestBehavior.translucent,
        onPointerHover: (e) => _updateAura(e.localPosition),
        onPointerMove: (e) => _updateAura(e.localPosition),
        onPointerDown: (e) => _spawnRipple(e.localPosition),
        child: Stack(fit: StackFit.expand, children: [
          widget.child,
          if (_cursorPos != null)
            Positioned(
              left: _cursorPos!.dx - 90,
              top: _cursorPos!.dy - 90,
              child: IgnorePointer(
                child: AnimatedOpacity(
                  opacity: _auraVisible ? 1 : 0,
                  duration: const Duration(milliseconds: 280),
                  child: Container(
                    width: 180,
                    height: 180,
                    decoration: const BoxDecoration(
                      shape: BoxShape.circle,
                      gradient: RadialGradient(
                        colors: [Color(0x2812F1A8), Color(0x1622D3EE), Color(0x00171717)],
                      ),
                    ),
                  ),
                ),
              ),
            ),
          for (final burst in _bursts)
            Positioned(
              key: ValueKey('tap_ripple_${burst.$1}'),
              left: burst.$2.dx - 42,
              top: burst.$2.dy - 42,
              child: IgnorePointer(
                child: _TapWaterRippleBurst(
                  onComplete: () {
                    if (mounted) setState(() => _bursts.removeWhere((b) => b.$1 == burst.$1));
                  },
                ),
              ),
            ),
        ]),
      );
}

class _TapWaterRippleBurst extends StatefulWidget {
  const _TapWaterRippleBurst({required this.onComplete});
  final VoidCallback onComplete;
  @override
  State<_TapWaterRippleBurst> createState() => _TapWaterRippleBurstState();
}

class _TapWaterRippleBurstState extends State<_TapWaterRippleBurst> with SingleTickerProviderStateMixin {
  late final AnimationController _controller = AnimationController(vsync: this, duration: const Duration(milliseconds: 580))
    ..addStatusListener((status) {
      if (status == AnimationStatus.completed) widget.onComplete();
    })
    ..forward();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
        animation: _controller,
        builder: (context, _) => CustomPaint(size: const Size(84, 84), painter: _TapRipplePainter(_controller.value)),
      );
}

class _TapRipplePainter extends CustomPainter {
  const _TapRipplePainter(this.progress);
  final double progress;

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    const colors = [Color(0xFF12F1A8), Color(0xFF22D3EE)];
    for (int i = 0; i < 2; i++) {
      final p = ((progress - i * 0.14) / (1.0 - i * 0.14)).clamp(0.0, 1.0);
      if (p <= 0) continue;
      final eased = Curves.easeOutCubic.transform(p);
      final paint = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1.5
        ..color = colors[i].withValues(alpha: (1.0 - eased) * 0.78);
      canvas.drawCircle(center, 6.0 + eased * 34.0, paint);
    }
  }

  @override
  bool shouldRepaint(_TapRipplePainter oldDelegate) => oldDelegate.progress != progress;
}
