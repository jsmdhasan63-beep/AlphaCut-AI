import 'dart:async';
import 'dart:convert';
import 'dart:ui' show ImageFilter, instantiateImageCodec;

import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show rootBundle;
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';
import 'desktop_runtime_stub.dart' if (dart.library.io) 'desktop_runtime_io.dart';
import 'mobile_ai_runner.dart';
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
  String aiAspect = 'Original';
  double? aiNaturalRatio;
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
  Uint8List? imageBytes;
  double? imageNaturalRatio;
  Uint8List? imageOutput;
  PlatformFile? aiMediaFile;
  String? aiMediaType;
  Uint8List? aiMediaBytes;
  String? aiMediaError;
  Uint8List? primaryReferenceBytes;
  Uint8List? aiOutput;
  String? aiOutputFilename;
  String aiOutputMediaType = 'image';
  String? aiOutputUrl;
  bool videoValidated = false;
  bool videoPlaying = false;
  double? videoNaturalRatio;
  Uint8List? videoPreviewFrameBytes;
  bool _promoVisible = true;
  int _promoSlide = 0;
  int nvInstalledCount = 0;
  bool nvBoltInstalled = false;
  bool nvVlInstalled = false;
  bool nvDownloading = false;
  bool _nvDownloadWasRunning = false;
  List<String> _nvDownloadingModels = const [];
  String? nvActiveModel;
  bool _nvStatusInitialized = false;
  Map<String, dynamic>? systemCapabilities;
  Map<String, dynamic>? updateInfo;
  bool checkingUpdate = false;
  bool applyingUpdate = false;
  late String _backendBaseUrl = _defaultBackendUrl;
  bool backendConnected = false;
  bool usingOfflineCatalog = false;
  String backendStatusMessage = 'Checking backend connection…';
  Map<String, String> _mobileApiKeys = <String, String>{};
  Timer? _promoTimer;
  Timer? _promoHideTimer;

  static const String _appVersion = '0.3.1-beta';
  static const String _githubLatestReleaseUrl = 'https://api.github.com/repos/jsmdhasan63-beep/AlphaCut-AI/releases/latest';

  static String get _defaultBackendUrl =>
      defaultTargetPlatform == TargetPlatform.android ? 'http://10.0.2.2:49152' : 'http://127.0.0.1:49152';

  String _normalizeBackendUrl(String raw) {
    var cleaned = raw.trim();
    if (cleaned.isEmpty) return _defaultBackendUrl;
    if (!cleaned.startsWith('http://') && !cleaned.startsWith('https://')) {
      cleaned = 'http://$cleaned';
    }
    while (cleaned.endsWith('/') && cleaned.length > 8) {
      cleaned = cleaned.substring(0, cleaned.length - 1);
    }
    return cleaned;
  }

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
    unawaited(_initStudioRuntime());
  }

  Future<void> _initStudioRuntime() async {
    final fallback = await _loadOfflineCatalogAsset();
    if (fallback != null && mounted && availableModelsData == null) {
      setState(() {
        availableModelsData = fallback;
        usingOfflineCatalog = true;
        backendStatusMessage = 'Connecting to $_backendBaseUrl…';
      });
    }
    final saved = await loadSavedBackendUrl();
    final savedKeys = await loadSavedApiKeys();
    if (mounted) {
      setState(() {
        if (saved != null && saved.isNotEmpty) {
          _backendBaseUrl = _normalizeBackendUrl(saved);
        }
        if (savedKeys.isNotEmpty) {
          _mobileApiKeys = savedKeys;
        }
      });
    }
    _verifyBridgeLaunch();
    unawaited(_refreshNvidiaStatus());
    unawaited(_syncAvailableModels());
    unawaited(_checkAppUpdate());
    await ensureEmbeddedBackendRunning();
    if (mounted) {
      unawaited(_refreshNvidiaStatus());
      unawaited(_syncAvailableModels());
      unawaited(_checkAppUpdate());
    }
  }

  ((int, int, int), bool, String) _parseSemver(String raw) {
    final cleaned = raw.trim().replaceFirst(RegExp(r'^[vV]'), '');
    final dashIdx = cleaned.indexOf('-');
    final core = dashIdx >= 0 ? cleaned.substring(0, dashIdx) : cleaned;
    final pre = dashIdx >= 0 ? cleaned.substring(dashIdx + 1).toLowerCase() : '';
    final nums = RegExp(r'\d+').allMatches(core).map((m) => int.tryParse(m.group(0) ?? '0') ?? 0).take(3).toList();
    while (nums.length < 3) {
      nums.add(0);
    }
    return ((nums[0], nums[1], nums[2]), pre.isEmpty, pre);
  }

  bool _isNewerSemver(String candidate, String current) {
    final (candCore, candStable, candPre) = _parseSemver(candidate);
    final (curCore, curStable, curPre) = _parseSemver(current);
    if (candCore.$1 != curCore.$1) return candCore.$1 > curCore.$1;
    if (candCore.$2 != curCore.$2) return candCore.$2 > curCore.$2;
    if (candCore.$3 != curCore.$3) return candCore.$3 > curCore.$3;
    if (candStable != curStable) return candStable && !curStable;
    return candPre.compareTo(curPre) > 0;
  }

  Map<String, dynamic>? _selectReleaseAsset(List<dynamic> rawAssets, String plat) {
    final assets = rawAssets.whereType<Map<String, dynamic>>().map((a) {
      return {
        'name': (a['name'] ?? '').toString(),
        'download_url': (a['browser_download_url'] ?? a['download_url'] ?? '').toString(),
      };
    }).toList();
    final rules = <String, List<List<String>>>{
      'windows': [['.exe'], ['windows', '.zip'], ['win', '.zip'], ['.zip']],
      'macos': [['.dmg'], ['macos', '.zip'], ['darwin', '.zip'], ['.zip']],
      'android': [['.apk']],
      'linux': [['.appimage'], ['.tar.gz'], ['.zip']],
    };
    for (final tokens in (rules[plat] ?? [['.zip']])) {
      for (final asset in assets) {
        final nameL = (asset['name'] as String).toLowerCase();
        final url = asset['download_url'] as String;
        if (url.isNotEmpty && tokens.every((t) => nameL.contains(t))) {
          return asset;
        }
      }
    }
    return null;
  }

  Future<Map<String, dynamic>?> _fetchDirectGithubUpdate() async {
    final resp = await http.get(
      Uri.parse(_githubLatestReleaseUrl),
      headers: const {'Accept': 'application/vnd.github+json', 'User-Agent': 'AlphaCut-AI-Studio'},
    ).timeout(const Duration(seconds: 6));
    if (resp.statusCode != 200) return null;
    final data = jsonDecode(resp.body) as Map<String, dynamic>;
    final tag = (data['tag_name'] ?? '').toString().trim();
    if (tag.isEmpty) return null;
    final latestClean = tag.replaceFirst(RegExp(r'^[vV]'), '');
    final asset = _selectReleaseAsset((data['assets'] as List<dynamic>?) ?? const [], _updatePlatform);
    return {
      'ok': true,
      'enabled': true,
      'available': _isNewerSemver(latestClean, _appVersion),
      'current_version': _appVersion,
      'latest_version': latestClean,
      'tag_name': tag,
      'release_name': (data['name'] ?? tag).toString(),
      'release_url': (data['html_url'] ?? '').toString(),
      'platform': _updatePlatform,
      'asset': asset,
    };
  }

  Future<void> _checkAppUpdate({bool showFeedback = false}) async {
    if (mounted) setState(() => checkingUpdate = true);
    try {
      Map<String, dynamic>? data;
      try {
        final uri = _apiUri('/api/system/update-check').replace(queryParameters: {'platform': _updatePlatform});
        final resp = await http.get(uri).timeout(const Duration(seconds: 4));
        if (resp.statusCode == 200) {
          data = jsonDecode(resp.body) as Map<String, dynamic>;
        }
      } catch (_) {}
      data ??= await _fetchDirectGithubUpdate();
      if (data != null && mounted) {
        setState(() {
          updateInfo = data;
          if (showFeedback) {
            if (data!['available'] == true) {
              notice = 'Update available: v${data['latest_version']} (current ${data['current_version']}).';
            } else {
              notice = (data['reason'] as String?) ?? 'You are running the latest version (${data['current_version']}).';
            }
          }
        });
      } else if (showFeedback && mounted) {
        showNotice('Could not reach update check endpoint.');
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
      if (defaultTargetPlatform == TargetPlatform.android) {
        final assetUrl = ((updateInfo?['asset'] as Map<String, dynamic>?)?['download_url'] as String?) ?? '';
        final releaseUrl = (updateInfo?['release_url'] as String?) ?? '';
        final targetUrl = assetUrl.startsWith('https://') ? assetUrl : releaseUrl;
        if (targetUrl.startsWith('https://')) {
          await launchUrl(Uri.parse(targetUrl), mode: LaunchMode.externalApplication);
          if (mounted) showNotice('Opened latest Android APK download in browser.');
          return;
        }
      }
      final resp = await http.post(_apiUri('/api/system/update-apply'), body: {'platform': _updatePlatform, 'install': 'true'}).timeout(const Duration(minutes: 3));
      final data = jsonDecode(resp.body) as Map<String, dynamic>;
      if (resp.statusCode != 200) throw Exception(data['detail'] ?? 'Update apply failed.');
      final msg = (data['message'] as String?) ?? 'Update downloaded cleanly.';
      if (mounted) showNotice(msg);
    } catch (err) {
      final assetUrl = ((updateInfo?['asset'] as Map<String, dynamic>?)?['download_url'] as String?) ?? '';
      final releaseUrl = (updateInfo?['release_url'] as String?) ?? '';
      final fallbackUrl = assetUrl.startsWith('https://') ? assetUrl : releaseUrl;
      if (fallbackUrl.startsWith('https://')) {
        unawaited(launchUrl(Uri.parse(fallbackUrl), mode: LaunchMode.externalApplication));
        if (mounted) showNotice('Opened release download page in browser.');
      } else if (mounted) {
        showNotice('Update failed: $err');
      }
    } finally {
      if (mounted) setState(() => applyingUpdate = false);
    }
  }

  Future<Map<String, dynamic>?> _loadOfflineCatalogAsset() async {
    try {
      final raw = await rootBundle.loadString('assets/offline_models_catalog.json');
      final decoded = jsonDecode(raw);
      if (decoded is Map<String, dynamic>) return decoded;
    } catch (_) {}
    return null;
  }

  Future<void> _syncAvailableModels({bool forceLive = false, bool showFeedback = false}) async {
    if (mounted) {
      setState(() {
        syncingModels = true;
        if (!backendConnected) {
          backendStatusMessage = 'Connecting to $_backendBaseUrl…';
        }
      });
    }
    try {
      final uri = _apiUri(forceLive ? '/api/models/sync' : '/api/models/available');
      final resp = forceLive
          ? await http.post(uri).timeout(const Duration(seconds: 6))
          : await http.get(uri).timeout(const Duration(seconds: 3));
      if (resp.statusCode == 200) {
        final data = jsonDecode(resp.body) as Map<String, dynamic>;
        if (!mounted) return;
        setState(() {
          availableModelsData = data;
          backendConnected = true;
          usingOfflineCatalog = false;
          backendStatusMessage = 'Connected · $_backendBaseUrl';
          internetConnected = (data['internet_connected'] as bool?) ?? internetConnected;
          final count = (data['available_count'] as int?) ?? 0;
          if (showFeedback) {
            notice = count > 0
                ? 'Synced $count available model provider(s) from $_backendBaseUrl.'
                : 'Connected to $_backendBaseUrl. Add an API key or install a local model to unlock models.';
          }
        });
        return;
      }
      throw Exception('HTTP ${resp.statusCode}');
    } catch (_) {
      final fallback = await _loadOfflineCatalogAsset();
      if (!mounted) return;
      setState(() {
        backendConnected = false;
        usingOfflineCatalog = fallback != null;
        if (fallback != null && (availableModelsData == null || availableModelsData?['offline_catalog'] == true || forceLive)) {
          availableModelsData = fallback;
        }
        backendStatusMessage = defaultTargetPlatform == TargetPlatform.android
            ? 'Backend unreachable at $_backendBaseUrl · Showing offline model catalog'
            : 'Local backend unreachable at $_backendBaseUrl · Showing offline model catalog';
        if (showFeedback) {
          notice = defaultTargetPlatform == TargetPlatform.android
              ? 'Backend unreachable at $_backendBaseUrl. Showing bundled offline catalog. Set http://<PC_IP>:49152 or HTTPS URL in Backend Server settings.'
              : 'Could not reach backend at $_backendBaseUrl. Showing bundled offline model catalog.';
        }
      });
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
        final dlJob = (data['download_job'] as Map<String, dynamic>?) ?? const {};
        final runningNow = (dlJob['running'] as bool?) ?? false;
        final targetsNow = ((dlJob['target_models'] as List?) ?? const []).map((e) => e.toString()).toList();
        final dlError = dlJob['error'] as String?;
        final wasRunning = _nvDownloadWasRunning;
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
          _nvDownloadWasRunning = runningNow;
          _nvDownloadingModels = runningNow ? targetsNow : const [];
          nvActiveModel = activeNow;
          _nvStatusInitialized = true;
          if (data['capabilities'] is Map<String, dynamic>) {
            systemCapabilities = data['capabilities'] as Map<String, dynamic>;
          }
        });
        if (wasRunning && !runningNow && dlError != null && dlError.isNotEmpty) {
          showNotice(dlError);
        }
        final triggerModel = newlyInstalled ?? (autoActivateOnNewInstall && !runningNow ? activeNow : null);
        if (triggerModel != null) {
          await _syncAvailableModels();
          _autoActivateNvidiaInUI(triggerModel);
        } else if (wasRunning != runningNow || newlyInstalled != null) {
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
    StateSetter? refreshDialogState;
    unawaited(_fetchCapabilities().then((_) => refreshDialogState?.call(() {})));
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) {
          refreshDialogState = setModalState;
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
      ),
    );
    if (confirmed == true) {
      await _downloadNvidiaModel(modelId);
    }
  }

  Future<void> _openStudioMenu() async {
    StateSetter? refreshMenuState;
    final endpointController = TextEditingController(text: _backendBaseUrl);
    unawaited(_refreshNvidiaStatus().then((_) {
      if (mounted) refreshMenuState?.call(() {});
    }));
    await showDialog<void>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setMenuState) {
          refreshMenuState = setMenuState;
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
                    Expanded(child: Text('BACKEND SERVER', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10, fontWeight: FontWeight.w700, letterSpacing: 0.8))),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                      decoration: BoxDecoration(
                        color: backendConnected ? const Color(0x1F12F1A8) : const Color(0x1EF59E0B),
                        borderRadius: BorderRadius.circular(999),
                        border: Border.all(color: backendConnected ? const Color(0x5512F1A8) : const Color(0x55F59E0B)),
                      ),
                      child: Text(
                        backendConnected ? 'Connected' : 'Unreachable',
                        style: StudioTheme.textStyle(fontSize: 9, fontWeight: FontWeight.w700, color: backendConnected ? const Color(0xFF12F1A8) : const Color(0xFFFCD34D)),
                      ),
                    ),
                  ]),
                  const SizedBox(height: 4),
                  Text(
                    defaultTargetPlatform == TargetPlatform.android
                        ? 'Use http://<PC_IP>:49152 on same Wi-Fi, or a hosted HTTPS URL.'
                        : 'Default: http://127.0.0.1:49152 (or custom LAN/HTTPS backend).',
                    style: StudioTheme.textStyle(color: const Color(0xFF8C8C8C), fontSize: 9.5),
                  ),
                  const SizedBox(height: 6),
                  Row(children: [
                    Expanded(
                      child: TextField(
                        controller: endpointController,
                        style: StudioTheme.textStyle(fontSize: 11),
                        decoration: InputDecoration(
                          isDense: true,
                          contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                          hintText: _defaultBackendUrl,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    OutlinedButton.icon(
                      onPressed: () {
                        final normalized = _normalizeBackendUrl(endpointController.text);
                        setState(() {
                          _backendBaseUrl = normalized;
                          backendConnected = false;
                          backendStatusMessage = 'Connecting to $normalized…';
                        });
                        unawaited(saveBackendUrl(normalized));
                        unawaited(_refreshNvidiaStatus());
                        unawaited(_syncAvailableModels(forceLive: true, showFeedback: true));
                        unawaited(_checkAppUpdate());
                        Navigator.of(ctx).pop();
                      },
                      style: OutlinedButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8), minimumSize: Size.zero),
                      icon: const Icon(Icons.link, size: 13),
                      label: const Text('Connect', style: TextStyle(fontSize: 10)),
                    ),
                  ]),
                  const Divider(height: 20, color: Color(0xFF2A2A2A)),
                  Row(children: [
                    Expanded(
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text('STANDALONE API KEYS', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10, fontWeight: FontWeight.w700, letterSpacing: 0.8)),
                        const SizedBox(height: 2),
                        Text('Use AI Mode directly on mobile without a PC backend.', style: StudioTheme.textStyle(color: const Color(0xFF8C8C8C), fontSize: 9.5)),
                      ]),
                    ),
                    const SizedBox(width: 8),
                    OutlinedButton.icon(
                      onPressed: () {
                        Navigator.of(ctx).pop();
                        _openMobileApiKeysDialog();
                      },
                      style: OutlinedButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8), minimumSize: Size.zero),
                      icon: const Icon(Icons.vpn_key_outlined, size: 13),
                      label: Text('API Keys (${_mobileApiKeys.values.where((v) => v.isNotEmpty).length})', style: const TextStyle(fontSize: 10)),
                    ),
                  ]),
                  const Divider(height: 20, color: Color(0xFF2A2A2A)),
                  Row(children: [
                    Expanded(
                      child: Text(
                        'App $_appVersion · Keys preserved in AppData',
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
      ),
    );
    endpointController.dispose();
  }

  Future<void> _openMobileApiKeysDialog() async {
    final fields = <(String, String, String)>[
      ('gemini', 'Gemini API Key', 'AIza...'),
      ('openai', 'OpenAI API Key', 'sk-...'),
      ('bria', 'Bria API Key', 'Bria token'),
      ('aiml', 'AIML API Key', 'AIML key'),
      ('openrouter', 'OpenRouter Key (Better Only)', 'sk-or-...'),
      ('groq', 'Groq API Key', 'gsk_...'),
      ('nvidia_nim', 'NVIDIA NIM API Key', 'nvapi-...'),
    ];
    final controllers = {
      for (final f in fields) f.$1: TextEditingController(text: _mobileApiKeys[f.$1] ?? ''),
    };
    await showDialog<void>(
      context: context,
      builder: (ctx) => Dialog(
        backgroundColor: const Color(0xFF161616),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16), side: const BorderSide(color: Color(0xFF343434))),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 440),
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(18),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
              Row(children: [
                Expanded(child: Text('Standalone API Keys', style: StudioTheme.textStyle(fontSize: 15, fontWeight: FontWeight.w700))),
                IconButton(onPressed: () => Navigator.of(ctx).pop(), icon: const Icon(Icons.close, size: 18), tooltip: 'Close'),
              ]),
              Text('Saved privately on this device for direct AI Mode calls when no PC backend is connected.', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 10)),
              const SizedBox(height: 12),
              for (final f in fields) ...[
                Text(f.$2, style: StudioTheme.textStyle(color: const Color(0xFFBEBEBE), fontSize: 10, fontWeight: FontWeight.w600)),
                const SizedBox(height: 4),
                TextField(
                  controller: controllers[f.$1],
                  obscureText: true,
                  style: StudioTheme.textStyle(fontSize: 11),
                  decoration: InputDecoration(
                    isDense: true,
                    contentPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                    hintText: f.$3,
                  ),
                ),
                const SizedBox(height: 10),
              ],
              Row(mainAxisAlignment: MainAxisAlignment.end, children: [
                TextButton(onPressed: () => Navigator.of(ctx).pop(), child: const Text('Cancel')),
                const SizedBox(width: 8),
                FilledButton.icon(
                  onPressed: () {
                    final updated = <String, String>{
                      for (final e in controllers.entries) e.key: e.value.text.trim(),
                    };
                    setState(() {
                      _mobileApiKeys = updated;
                      final count = updated.values.where((v) => v.isNotEmpty).length;
                      notice = count > 0
                          ? 'Saved $count mobile API key(s) on device.'
                          : 'Removed saved device API keys.';
                    });
                    unawaited(saveApiKeys(updated));
                    Navigator.of(ctx).pop();
                  },
                  icon: const Icon(Icons.check, size: 15),
                  label: const Text('Save Keys'),
                ),
              ]),
            ]),
          ),
        ),
      ),
    );
    for (final c in controllers.values) {
      c.dispose();
    }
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
    try {
      final uri = _apiUri('/api/bridge').replace(queryParameters: {'bridge': host, 'bridge_token': token});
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

  static const Map<String, double> _aspectRatioMap = {
    '1:1': 1.0,
    '16:9': 16 / 9,
    '9:16': 9 / 16,
    '4:5': 4 / 5,
    '5:4': 5 / 4,
    '4:3': 4 / 3,
    '3:4': 3 / 4,
  };

  String _detectNearestRatioLabel(double? ratio) {
    if (ratio == null || ratio <= 0) return 'Original';
    var best = 'Original';
    var bestDiff = 0.08;
    for (final entry in _aspectRatioMap.entries) {
      final diff = (ratio - entry.value).abs() / entry.value;
      if (diff < bestDiff) {
        bestDiff = diff;
        best = entry.key;
      }
    }
    return best;
  }

  Future<double?> _probeImageRatio(Uint8List bytes) async {
    try {
      final codec = await instantiateImageCodec(bytes);
      final frame = await codec.getNextFrame();
      final w = frame.image.width;
      final h = frame.image.height;
      frame.image.dispose();
      codec.dispose();
      return (w > 0 && h > 0) ? (w / h) : null;
    } catch (_) {
      return null;
    }
  }

  double? _probeVideoRatio(Uint8List rawBytes, String filename) {
    if (rawBytes.length < 8) return null;
    final ext = filename.contains('.') ? filename.split('.').last.toLowerCase() : '';
    final isIso = ext == 'mp4' || ext == 'mov' || ext.isEmpty;
    if (isIso) {
      var pos = 0;
      while (pos + 4 <= rawBytes.length) {
        final idx = _indexOfAscii(rawBytes, 'tkhd', pos);
        if (idx < 0) break;
        final payload = idx + 4;
        if (payload < rawBytes.length) {
          final version = rawBytes[payload];
          final dimOff = payload + (version == 1 ? 88 : 76);
          if (dimOff + 8 <= rawBytes.length) {
            final wFp = (rawBytes[dimOff] << 24) | (rawBytes[dimOff + 1] << 16) | (rawBytes[dimOff + 2] << 8) | rawBytes[dimOff + 3];
            final hFp = (rawBytes[dimOff + 4] << 24) | (rawBytes[dimOff + 5] << 16) | (rawBytes[dimOff + 6] << 8) | rawBytes[dimOff + 7];
            final w = wFp >> 16;
            final h = hFp >> 16;
            if (w >= 16 && w <= 16384 && h >= 16 && h <= 16384) {
              return w / h;
            }
          }
        }
        pos = idx + 4;
      }
    }
    if (ext == 'webm' || (rawBytes.length >= 4 && rawBytes[0] == 0x1A && rawBytes[1] == 0x45 && rawBytes[2] == 0xDF && rawBytes[3] == 0xA3)) {
      for (var i = 0; i + 4 < rawBytes.length; i++) {
        if (rawBytes[i] != 0xB0) continue;
        final szB = rawBytes[i + 1];
        if (szB >= 0x81 && szB <= 0x84) {
          final nBytes = szB & 0x7F;
          final wEnd = i + 2 + nBytes;
          if (wEnd + 3 <= rawBytes.length && rawBytes[wEnd] == 0xBA) {
            final hSz = rawBytes[wEnd + 1];
            if (hSz >= 0x81 && hSz <= 0x84) {
              final hN = hSz & 0x7F;
              final hEnd = wEnd + 2 + hN;
              if (hEnd <= rawBytes.length) {
                var w = 0;
                for (var j = i + 2; j < wEnd; j++) {
                  w = (w << 8) | rawBytes[j];
                }
                var h = 0;
                for (var j = wEnd + 2; j < hEnd; j++) {
                  h = (h << 8) | rawBytes[j];
                }
                if (w >= 16 && w <= 16384 && h >= 16 && h <= 16384) {
                  return w / h;
                }
              }
            }
          }
        }
      }
    }
    return null;
  }

  int _indexOfAscii(Uint8List bytes, String tag, int start) {
    final codeUnits = tag.codeUnits;
    final limit = bytes.length - codeUnits.length;
    for (var i = start; i <= limit; i++) {
      var match = true;
      for (var j = 0; j < codeUnits.length; j++) {
        if (bytes[i + j] != codeUnits[j]) {
          match = false;
          break;
        }
      }
      if (match) return i;
    }
    return -1;
  }

  String _extractErrorMessage(http.Response response, String fallback) {
    final raw = response.body.trim();
    if (raw.isEmpty) return '$fallback (HTTP ${response.statusCode})';
    try {
      final decoded = jsonDecode(raw);
      if (decoded is Map<String, dynamic> && decoded['detail'] != null) {
        return decoded['detail'].toString();
      }
    } catch (_) {
      // Backend may return plain text or HTML on unexpected server errors.
    }
    return raw.length > 240 ? '${raw.substring(0, 240)}…' : raw;
  }

  String _formatRequestError(Object error) {
    if (error is TimeoutException) {
      return 'Request timed out — check your connection to $_backendBaseUrl or tap Retry.';
    }
    final raw = error.toString().replaceFirst('Exception: ', '');
    if (raw.contains('SocketException') ||
        raw.contains('SocketConnection') ||
        raw.contains('Connection refused') ||
        raw.contains('Connection timed out') ||
        raw.contains('errno = 110') ||
        raw.contains('Failed host lookup')) {
      return 'Cannot reach AlphaCut backend at $_backendBaseUrl. Open Studio Menu (⋮) → Backend Server to enter http://<PC_IP>:49152 or a hosted HTTPS URL, then retry.';
    }
    return raw;
  }

  Future<void> pickImage() async {
    final result = await FilePicker.platform.pickFiles(type: FileType.custom, allowedExtensions: ['png', 'jpg', 'jpeg', 'webp'], withData: true);
    if (result == null || result.files.isEmpty) return;
    final file = result.files.first;
    if (file.size > 25 * 1024 * 1024) return showNotice('Image must be 25 MB or smaller.');
    final bytes = await _resolveFileBytes(file);
    final ratio = bytes != null ? await _probeImageRatio(bytes) : null;
    final detectedAspect = _detectNearestRatioLabel(ratio);
    if (!mounted) return;
    setState(() {
      imageFile = file;
      imageBytes = bytes;
      imageNaturalRatio = ratio;
      imageAspect = detectedAspect;
      imageOutput = null;
      notice = detectedAspect == 'Original'
          ? 'Image selected and ready for local ONNX processing.'
          : 'Image selected ($detectedAspect detected) and ready for local ONNX processing.';
    });
  }

  Future<void> pickVideo() async {
    final result = await FilePicker.platform.pickFiles(type: FileType.custom, allowedExtensions: ['mp4', 'mov', 'webm'], withData: true);
    if (result == null || result.files.isEmpty) return;
    final file = result.files.first;
    if (file.size >= 50 * 1024 * 1024) {
      setState(() {
        videoFile = null;
        videoNaturalRatio = null;
        videoAspect = 'Original';
        videoPreviewFrameBytes = null;
        videoValidated = false;
        videoPlaying = false;
        notice = 'Video must be smaller than 50 MB. Files at exactly 50 MB are rejected.';
      });
      return;
    }
    final bytes = await _resolveFileBytes(file);
    final probedRatio = bytes != null ? _probeVideoRatio(bytes, file.name) : null;
    final detectedAspect = _detectNearestRatioLabel(probedRatio);
    if (!mounted) return;
    setState(() {
      videoFile = file;
      videoNaturalRatio = probedRatio;
      videoAspect = detectedAspect;
      videoPreviewFrameBytes = null;
      videoValidated = false;
      videoPlaying = false;
      notice = detectedAspect == 'Original'
          ? 'Video selected and below the strict 50 MB limit.'
          : 'Video selected ($detectedAspect detected) and ready to validate.';
    });
  }

  Future<void> pickAiMedia() async {
    final result = await FilePicker.platform.pickFiles(
      type: FileType.custom,
      allowedExtensions: ['png', 'jpg', 'jpeg', 'webp', 'mp4', 'mov', 'webm'],
      withData: true,
    );
    if (result == null || result.files.isEmpty) return;
    final file = result.files.first;
    final ext = file.name.contains('.') ? file.name.split('.').last.toLowerCase() : '';
    const imgExts = {'png', 'jpg', 'jpeg', 'webp'};
    const vidExts = {'mp4', 'mov', 'webm'};
    if (!imgExts.contains(ext) && !vidExts.contains(ext)) {
      const msg = 'Unsupported file type. Choose PNG, JPG, JPEG, WEBP, MP4, MOV, or WEBM.';
      setState(() { aiMediaError = msg; notice = msg; });
      return;
    }
    final isVid = vidExts.contains(ext);
    if (isVid && file.size >= 50 * 1024 * 1024) {
      const msg = 'Video must be smaller than 50 MB. Files at exactly 50 MB are rejected.';
      setState(() { aiMediaError = msg; notice = msg; });
      return;
    }
    if (!isVid && file.size > 25 * 1024 * 1024) {
      const msg = 'Imported image must be 25 MB or smaller.';
      setState(() { aiMediaError = msg; notice = msg; });
      return;
    }
    final bytes = await _resolveFileBytes(file);
    if (bytes == null || bytes.isEmpty) {
      const msg = 'Imported file could not be read. Please choose it again.';
      setState(() { aiMediaError = msg; notice = msg; });
      return;
    }
    if (!isVid) {
      final ratio = await _probeImageRatio(bytes);
      if (ratio == null) {
        const msg = 'Selected image could not be decoded as PNG, JPG, or WEBP.';
        if (mounted) setState(() { aiMediaError = msg; notice = msg; });
        return;
      }
      final detected = _detectNearestRatioLabel(ratio);
      if (!mounted) return;
      setState(() {
        aiMediaFile = file;
        aiMediaType = 'image';
        aiMediaBytes = bytes;
        aiMediaError = null;
        aiOutput = null;
        aiOutputUrl = null;
        aiNaturalRatio = ratio;
        aiAspect = detected;
        notice = detected == 'Original'
            ? 'Image imported into AI Mode.'
            : 'Image imported into AI Mode ($detected detected).';
      });
      return;
    }

    final headerRatio = _probeVideoRatio(bytes, file.name);
    final headerDetected = _detectNearestRatioLabel(headerRatio);
    if (!mounted) return;
    setState(() {
      aiMediaFile = file;
      aiMediaType = 'video';
      aiMediaBytes = null;
      aiMediaError = null;
      aiOutput = null;
      aiOutputUrl = null;
      aiNaturalRatio = headerRatio;
      aiAspect = headerDetected;
      isProcessing = true;
      activeLoadingWorkspace = 2;
      notice = 'Analyzing imported video aspect ratio…';
    });
    try {
      final reachable = backendConnected ? true : await _probeBackendReachable();
      if (!reachable) throw Exception(_unreachableBackendMessage());
      final request = http.MultipartRequest('POST', _apiUri('/api/video/validate'));
      request.fields['quality'] = aiQuality;
      request.fields['aspect_ratio'] = aiAspect;
      request.files.add(http.MultipartFile.fromBytes('file', bytes, filename: file.name));
      final streamed = await request.send().timeout(const Duration(minutes: 2));
      final response = await http.Response.fromStream(streamed);
      if (response.statusCode != 200) throw Exception(_extractErrorMessage(response, 'Video import failed'));
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      Uint8List? frameBytes;
      final previewPath = data['preview_url'] as String?;
      if (previewPath != null && previewPath.isNotEmpty) {
        final frameResp = await http.get(_apiUri(previewPath).replace(queryParameters: {'preview': '1'})).timeout(const Duration(seconds: 30));
        if (frameResp.statusCode == 200 && frameResp.bodyBytes.isNotEmpty) {
          frameBytes = frameResp.bodyBytes;
        }
      }
      final rawW = data['width'];
      final rawH = data['height'];
      double? ratio = headerRatio;
      if (rawW is num && rawH is num && rawH > 0) {
        ratio = rawW.toDouble() / rawH.toDouble();
      } else if (frameBytes != null) {
        ratio = await _probeImageRatio(frameBytes);
      }
      final detected = (data['detected_aspect_ratio'] as String?) ?? _detectNearestRatioLabel(ratio);
      if (!mounted) return;
      setState(() {
        aiMediaBytes = frameBytes;
        aiMediaError = null;
        aiNaturalRatio = ratio;
        aiAspect = detected;
        notice = detected == 'Original'
            ? 'Video imported into AI Mode (${file.name}).'
            : 'Video imported into AI Mode ($detected detected).';
      });
    } catch (error) {
      if (mounted) {
        final errMsg = 'Video import failed: ${_formatRequestError(error)}';
        setState(() {
          aiMediaError = errMsg;
          aiMediaFile = null;
          aiMediaType = null;
          aiMediaBytes = null;
          aiNaturalRatio = null;
          aiAspect = 'Original';
          notice = errMsg;
        });
      }
    } finally {
      if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; });
    }
  }

  Future<void> _clearAiMedia() async {
    double? refRatio;
    String refAspect = 'Original';
    if (references.isNotEmpty && primaryReferenceBytes != null) {
      refRatio = await _probeImageRatio(primaryReferenceBytes!);
      refAspect = _detectNearestRatioLabel(refRatio);
    }
    if (!mounted) return;
    setState(() {
      aiMediaFile = null;
      aiMediaType = null;
      aiMediaBytes = null;
      aiMediaError = null;
      aiNaturalRatio = refRatio;
      aiAspect = refAspect;
      notice = 'Imported AI media removed.';
    });
  }

  Future<void> pickReferences() async {
    final result = await FilePicker.platform.pickFiles(type: FileType.image, allowMultiple: true, withData: true);
    if (result == null) return;
    if (result.files.length > 4) return showNotice('Select up to four reference images.');
    final firstBytes = result.files.isNotEmpty ? await _resolveFileBytes(result.files.first) : null;
    final ratio = firstBytes != null ? await _probeImageRatio(firstBytes) : null;
    final detectedAspect = _detectNearestRatioLabel(ratio);
    if (!mounted) return;
    setState(() {
      references = result.files;
      primaryReferenceBytes = firstBytes;
      aiNaturalRatio = ratio;
      aiAspect = detectedAspect;
      notice = detectedAspect == 'Original'
          ? '${references.length} reference image(s) selected.'
          : '${references.length} reference image(s) selected ($detectedAspect detected).';
    });
  }

  Future<Uint8List?> _resolveFileBytes(PlatformFile file) async {
    if (file.bytes != null && file.bytes!.isNotEmpty) return file.bytes;
    return readPlatformFileBytes(file.path);
  }

  Uri _apiUri(String path) {
    final base = Uri.tryParse(_backendBaseUrl.trim()) ?? Uri.http('127.0.0.1:49152');
    final cleanPath = path.startsWith('/') ? path : '/$path';
    final basePath = base.path.endsWith('/') ? base.path.substring(0, base.path.length - 1) : base.path;
    return base.replace(path: '$basePath$cleanPath');
  }

  Future<bool> _probeBackendReachable({Duration timeout = const Duration(milliseconds: 1800)}) async {
    try {
      final resp = await http.get(_apiUri('/api/health')).timeout(timeout);
      final ok = resp.statusCode == 200;
      if (mounted && ok != backendConnected) {
        setState(() {
          backendConnected = ok;
          if (ok) {
            usingOfflineCatalog = false;
            backendStatusMessage = 'Connected · $_backendBaseUrl';
          }
        });
      }
      return ok;
    } catch (_) {
      if (mounted && backendConnected) {
        setState(() {
          backendConnected = false;
          backendStatusMessage = defaultTargetPlatform == TargetPlatform.android
              ? 'Backend unreachable at $_backendBaseUrl · Showing offline model catalog'
              : 'Local backend unreachable at $_backendBaseUrl · Showing offline model catalog';
        });
      }
      return false;
    }
  }

  String _unreachableBackendMessage() => defaultTargetPlatform == TargetPlatform.android
      ? 'Cannot reach AlphaCut backend at $_backendBaseUrl. Open Studio Menu (⋮) → Backend Server to enter your PC LAN IP (http://<PC_IP>:49152) or hosted HTTPS URL.'
      : 'Cannot reach AlphaCut backend at $_backendBaseUrl. Start the backend or configure Backend Server URL in Studio Menu (⋮).';

  Future<void> processImage() async {
    if (imageFile == null) return showNotice('Choose an image first.');
    final bytes = imageBytes ?? await _resolveFileBytes(imageFile!);
    if (bytes == null || bytes.isEmpty) return showNotice('The selected image could not be read. Please choose it again.');
    imageNaturalRatio ??= await _probeImageRatio(bytes);
    setState(() {
      isProcessing = true;
      activeLoadingWorkspace = 0;
      notice = imageQuality == 'Upscale / Clean' ? 'Running local cutout & Upscale / Clean…' : 'Running local ONNX cutout…';
    });
    final (selEngine, selSub) = _currentSelectionFor('image', imageQuality);
    try {
      final reachable = backendConnected ? true : await _probeBackendReachable();
      if (!reachable) {
        if (defaultTargetPlatform == TargetPlatform.android) {
          if (mounted) {
            setState(() => notice = 'Backend offline · Running on-device Android ONNX cutout (u2netp)…');
          }
          final localPng = await runLocalMobileCutout(
            bytes,
            quality: imageQuality,
            backdrop: imageBackdrop,
            aspectRatio: imageAspect,
          );
          if (localPng != null && localPng.isNotEmpty) {
            if (!mounted) return;
            setState(() {
              imageOutput = localPng;
              imageRevealTick++;
              notice = 'Background removed on-device (Android ONNX · u2netp).';
            });
            return;
          }
        }
        throw Exception(_unreachableBackendMessage());
      }
      final request = http.MultipartRequest('POST', _apiUri('/api/cutout'));
      request.fields['quality'] = imageQuality;
      request.fields['backdrop'] = imageBackdrop;
      request.fields['aspect_ratio'] = imageAspect;
      request.fields['engine'] = selEngine.isNotEmpty ? selEngine : (imageQuality == 'Fast' ? 'Groq' : 'Bria');
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      final safeName = imageFile!.name.trim().isNotEmpty ? imageFile!.name.trim() : 'upload.png';
      request.files.add(http.MultipartFile.fromBytes('file', bytes, filename: safeName));
      final streamed = await request.send().timeout(const Duration(minutes: 5));
      final response = await http.Response.fromStream(streamed);
      if (response.statusCode != 200) {
        throw Exception(_extractErrorMessage(response, 'Cutout failed'));
      }
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      final download = await http.get(_apiUri(data['download'] as String)).timeout(const Duration(minutes: 2));
      if (download.statusCode != 200) throw Exception('Could not retrieve the processed PNG (HTTP ${download.statusCode}).');
      if (!mounted) return;
      final meta = data['meta'] as Map<String, dynamic>?;
      final tier = meta?['tier'];
      final detectedRatio = meta?['detected_aspect_ratio']?.toString();
      final metaW = meta?['width'];
      final metaH = meta?['height'];
      setState(() {
        imageOutput = download.bodyBytes;
        if (imageNaturalRatio == null && metaW is num && metaH is num && metaH > 0) {
          imageNaturalRatio = metaW.toDouble() / metaH.toDouble();
        }
        if (imageAspect == 'Original' && detectedRatio != null && detectedRatio.isNotEmpty && detectedRatio != 'Original') {
          imageAspect = detectedRatio;
        }
        imageRevealTick++;
        notice = imageQuality == 'Upscale / Clean'
            ? 'Upscale / Clean completed${tier != null ? ' ($tier)' : ''}.'
            : 'Background removed successfully${tier != null ? ' ($tier)' : ''}.';
      });
      unawaited(_syncAvailableModels());
    } catch (error) {
      if (mounted) showNotice('Image processing failed: ${_formatRequestError(error)}');
    } finally { if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; }); }
  }

  Future<void> upscaleImage() async {
    if (imageFile == null) return showNotice('Choose an image first.');
    final bytes = imageBytes ?? await _resolveFileBytes(imageFile!);
    if (bytes == null || bytes.isEmpty) return showNotice('The selected image could not be read. Please choose it again.');
    imageNaturalRatio ??= await _probeImageRatio(bytes);
    setState(() {
      isProcessing = true;
      activeLoadingWorkspace = 0;
      notice = 'Running Upscale / Clean enhancement…';
    });
    final (selEngine, selSub) = _currentSelectionFor('image', imageQuality);
    try {
      final reachable = backendConnected ? true : await _probeBackendReachable();
      if (!reachable) {
        if (defaultTargetPlatform == TargetPlatform.android) {
          final hasDirectKey = (_mobileApiKeys['bria']?.isNotEmpty ?? false) ||
              (_mobileApiKeys['gemini']?.isNotEmpty ?? false) ||
              (_mobileApiKeys['openai']?.isNotEmpty ?? false) ||
              (_mobileApiKeys['aiml']?.isNotEmpty ?? false);
          if (hasDirectKey) {
            final res = await MobileAiRunner.runDirect(
              provider: selEngine.isNotEmpty ? selEngine : 'Auto',
              mode: imageQuality == 'Better' ? 'Better' : 'Fast',
              workflow: 'Upscale & Enhance',
              prompt: 'Upscale and enhance image clarity cleanly while preserving subject details.',
              subModel: selSub,
              aspectRatio: imageAspect,
              width: 1024,
              height: 1024,
              references: [bytes],
              keys: _mobileApiKeys,
            );
            if (res.imageBytes != null && res.imageBytes!.isNotEmpty) {
              if (!mounted) return;
              setState(() {
                imageOutput = res.imageBytes;
                imageRevealTick++;
                notice = 'Upscale / Clean completed via ${res.provider} (${res.model}).';
              });
              return;
            }
          }
          final localPng = await runLocalMobileCutout(
            bytes,
            quality: 'Better',
            backdrop: imageBackdrop,
            aspectRatio: imageAspect,
          );
          if (localPng != null && localPng.isNotEmpty && mounted) {
            setState(() {
              imageOutput = localPng;
              imageRevealTick++;
              notice = 'Processed on-device (Android ONNX · u2netp). Add Bria/Gemini/OpenAI key in Studio Menu for cloud AI upscaling.';
            });
            return;
          }
        }
        throw Exception(_unreachableBackendMessage());
      }
      final request = http.MultipartRequest('POST', _apiUri('/api/enhance'));
      request.fields['provider'] = selEngine.isNotEmpty ? selEngine : 'Auto';
      request.fields['mode'] = imageQuality == 'Better' ? 'Better' : 'Fast';
      request.fields['aspect_ratio'] = imageAspect;
      request.fields['backdrop'] = imageBackdrop;
      request.fields['upscale_factor'] = '2.0';
      request.fields['preserve_alpha'] = 'true';
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      final safeName = imageFile!.name.trim().isNotEmpty ? imageFile!.name.trim() : 'upload.png';
      request.files.add(http.MultipartFile.fromBytes('file', bytes, filename: safeName));
      final streamed = await request.send().timeout(const Duration(minutes: 5));
      final response = await http.Response.fromStream(streamed);
      if (response.statusCode != 200) {
        throw Exception(_extractErrorMessage(response, 'Upscale / Clean failed'));
      }
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      final dlPath = (data['download'] ?? data['image_url']) as String?;
      if (dlPath == null || dlPath.isEmpty) throw Exception('Upscale / Clean returned no output file.');
      final download = await http.get(_apiUri(dlPath).replace(queryParameters: {'preview': '1'})).timeout(const Duration(minutes: 2));
      if (download.statusCode != 200) throw Exception('Could not retrieve the upscaled PNG (HTTP ${download.statusCode}).');
      if (!mounted) return;
      final respRatio = (data['aspect_ratio'] as String?) ?? (data['detected_aspect_ratio'] as String?);
      final rawW = data['width'];
      final rawH = data['height'];
      setState(() {
        imageOutput = download.bodyBytes;
        if (imageNaturalRatio == null && rawW is num && rawH is num && rawH > 0) {
          imageNaturalRatio = rawW.toDouble() / rawH.toDouble();
        }
        if (imageAspect == 'Original' && respRatio != null && respRatio.isNotEmpty && respRatio != 'Original') {
          imageAspect = respRatio;
        }
        imageRevealTick++;
        notice = (data['status'] as String?) ?? 'Upscale / Clean completed.';
      });
      unawaited(_syncAvailableModels());
    } catch (error) {
      if (mounted) showNotice('Upscale / Clean failed: ${_formatRequestError(error)}');
    } finally {
      if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; });
    }
  }

  Future<void> downloadImage() async {
    if (imageOutput == null) return showNotice('No processed PNG is available yet.');
    final rawName = (imageFile?.name ?? '').trim();
    final dotIdx = rawName.lastIndexOf('.');
    final baseRaw = dotIdx > 0 ? rawName.substring(0, dotIdx) : rawName;
    final cleanBase = baseRaw.replaceAll(RegExp(r'[^\w\-.]+'), '-').replaceAll(RegExp(r'-+' ), '-').replaceAll(RegExp(r'^[-.]+|[-.]+$'), '');
    final defaultFileName = cleanBase.isEmpty ? 'alphacut-cutout.png' : 'alphacut-cutout-$cleanBase.png';
    final path = await FilePicker.platform.saveFile(fileName: defaultFileName, bytes: imageOutput!, type: FileType.custom, allowedExtensions: ['png']);
    if (path == null) return;
    try {
      final savedPath = await writePlatformFileBytes(path, imageOutput!, requiredExt: 'png');
      if (mounted) showNotice(savedPath != null && savedPath.isNotEmpty ? 'PNG saved to $savedPath' : 'PNG saved.');
    } catch (err) {
      if (mounted) showNotice('Could not save PNG: $err');
    }
  }

  Future<void> validateVideo() async {
    if (videoFile == null) return showNotice('Choose a video smaller than 50 MB.');
    if (videoFile!.size >= 50 * 1024 * 1024) return showNotice('Video must be smaller than 50 MB.');
    final bytes = await _resolveFileBytes(videoFile!);
    if (bytes == null || bytes.isEmpty) return showNotice('The selected video could not be read. Please choose it again.');
    setState(() { isProcessing = true; activeLoadingWorkspace = 1; notice = 'Validating video…'; });
    final (selEngine, selSub) = _currentSelectionFor('video', videoQuality);
    try {
      final reachable = backendConnected ? true : await _probeBackendReachable();
      if (!reachable) throw Exception(_unreachableBackendMessage());
      final request = http.MultipartRequest('POST', _apiUri('/api/video/validate'));
      request.fields['quality'] = videoQuality;
      request.fields['aspect_ratio'] = videoAspect;
      request.fields['engine'] = selEngine.isNotEmpty ? selEngine : (videoQuality == 'Fast' ? 'Groq' : 'Bria');
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      request.files.add(http.MultipartFile.fromBytes('file', bytes, filename: videoFile!.name));
      final streamed = await request.send().timeout(const Duration(minutes: 2));
      final response = await http.Response.fromStream(streamed);
      if (response.statusCode != 200) throw Exception(_extractErrorMessage(response, 'Video validation failed'));
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      Uint8List? frameBytes;
      final previewPath = data['preview_url'] as String?;
      if (previewPath != null && previewPath.isNotEmpty) {
        final frameResp = await http.get(_apiUri(previewPath).replace(queryParameters: {'preview': '1'})).timeout(const Duration(seconds: 30));
        if (frameResp.statusCode == 200 && frameResp.bodyBytes.isNotEmpty) {
          frameBytes = frameResp.bodyBytes;
        }
      }
      final rawW = data['width'];
      final rawH = data['height'];
      double? ratio;
      if (rawW is num && rawH is num && rawH > 0) {
        ratio = rawW.toDouble() / rawH.toDouble();
      } else if (frameBytes != null) {
        ratio = await _probeImageRatio(frameBytes);
      }
      final detected = (data['detected_aspect_ratio'] as String?) ?? _detectNearestRatioLabel(ratio);
      if (mounted) {
        setState(() {
          videoValidated = true;
          if (frameBytes != null) videoPreviewFrameBytes = frameBytes;
          if (ratio != null) videoNaturalRatio = ratio;
          if (videoAspect == 'Original' && detected != 'Original') videoAspect = detected;
          videoRevealTick++;
          notice = (data['message'] as String?) ?? 'Video validated.';
        });
      }
    } catch (error) { if (mounted) showNotice('Video validation failed: ${_formatRequestError(error)}'); }
    finally { if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; }); }
  }

  (int, int) _aiTargetDimensions(String aspect, double? naturalRatio) {
    const dimMap = <String, (int, int)>{
      '1:1': (1024, 1024),
      '16:9': (1344, 768),
      '9:16': (768, 1344),
      '4:5': (896, 1120),
      '5:4': (1120, 896),
      '4:3': (1152, 864),
      '3:4': (864, 1152),
    };
    final effective = aspect == 'Original' ? _detectNearestRatioLabel(naturalRatio) : aspect;
    if (dimMap.containsKey(effective)) return dimMap[effective]!;
    if (naturalRatio != null && naturalRatio > 0) {
      if (naturalRatio >= 1.0) {
        final h = (1024.0 / naturalRatio).round().clamp(512, 1344);
        return (1024, (h ~/ 8) * 8);
      }
      final w = (1024.0 * naturalRatio).round().clamp(512, 1344);
      return ((w ~/ 8) * 8, 1024);
    }
    return (1024, 1024);
  }

  Future<void> runAI() async {
    final prompt = promptController.text.trim();
    final isEnhance = selectedTool == 'Upscale & Enhance';
    if (prompt.isEmpty && aiMediaFile == null && references.isEmpty) return showNotice('Enter a creative direction or import an image/video first.');
    if (references.length > 4) return showNotice('Use up to four reference images.');
    final (selProv, selSub) = _currentSelectionFor('ai', aiQuality);
    final chosenProv = selProv.isNotEmpty ? selProv : 'Auto';
    final targetDefault = aiQuality == 'Better' ? 'Bria AI' : 'Groq';
    final effectiveAspect = aiAspect == 'Original' ? _detectNearestRatioLabel(aiNaturalRatio) : aiAspect;
    final (targetW, targetH) = _aiTargetDimensions(effectiveAspect, aiNaturalRatio);
    setState(() {
      isProcessing = true;
      activeLoadingWorkspace = 2;
      notice = chosenProv == 'Auto'
          ? 'Smart routing ($aiQuality default: $targetDefault)…'
          : 'Running $aiQuality Mode via $chosenProv…';
    });
    try {
      final reachable = backendConnected ? true : await _probeBackendReachable();
      final fullPrompt = prompt.isEmpty
          ? (isEnhance ? 'Workflow: $selectedTool. Enhance detail clarity cleanly.' : 'Workflow: $selectedTool. Cutout and refine subject cleanly.')
          : '$prompt\nWorkflow: $selectedTool. Camera: $camera. Look: $look.';
      if (!reachable) {
        final refList = <Uint8List>[];
        if (aiMediaBytes != null && aiMediaBytes!.isNotEmpty) {
          refList.add(aiMediaBytes!);
        } else if (aiMediaFile != null) {
          final mb = await _resolveFileBytes(aiMediaFile!);
          if (mb != null && mb.isNotEmpty) refList.add(mb);
        }
        for (final ref in references) {
          final rb = await _resolveFileBytes(ref);
          if (rb != null && rb.isNotEmpty) refList.add(rb);
        }
        MobileAiResult? directRes;
        String? directError;
        try {
          directRes = await MobileAiRunner.runDirect(
            provider: chosenProv,
            mode: aiQuality,
            workflow: selectedTool,
            prompt: fullPrompt,
            subModel: selSub,
            aspectRatio: effectiveAspect,
            width: targetW,
            height: targetH,
            references: refList,
            keys: _mobileApiKeys,
          );
        } catch (err) {
          directError = err.toString().replaceFirst('Exception: ', '');
        }
        if (directRes != null && directRes.imageBytes != null && directRes.imageBytes!.isNotEmpty) {
          final outRatio = await _probeImageRatio(directRes.imageBytes!);
          if (!mounted) return;
          setState(() {
            aiOutput = directRes!.imageBytes;
            aiOutputUrl = null;
            aiOutputFilename = null;
            aiOutputMediaType = 'image';
            if (outRatio != null) aiNaturalRatio = outRatio;
            aiRevealTick++;
            notice = 'AI completed via ${directRes.provider} (${directRes.model}).';
          });
          return;
        }
        if (defaultTargetPlatform == TargetPlatform.android && refList.isNotEmpty) {
          final localPng = await runLocalMobileCutout(
            refList.first,
            quality: aiQuality,
            backdrop: 'Alpha',
            aspectRatio: effectiveAspect,
          );
          if (localPng != null && localPng.isNotEmpty && mounted) {
            final outRatio = await _probeImageRatio(localPng);
            setState(() {
              aiOutput = localPng;
              aiOutputUrl = null;
              aiOutputFilename = null;
              aiOutputMediaType = 'image';
              if (outRatio != null) aiNaturalRatio = outRatio;
              aiRevealTick++;
              notice = directRes?.directive != null
                  ? '${directRes!.provider} (${directRes.model}) + Android ONNX: ${directRes.directive}'
                  : 'Processed on-device (Android ONNX · u2netp). Add API keys in Studio Menu (⋮) → API Keys for cloud AI generation.';
            });
            return;
          }
        }
        if (directRes?.directive != null && directRes!.directive!.isNotEmpty) {
          if (mounted) showNotice('${directRes.provider} (${directRes.model}): ${directRes.directive}');
          return;
        }
        throw Exception(directError ?? _unreachableBackendMessage());
      }
      final request = http.MultipartRequest('POST', _apiUri('/api/ai/run'));
      request.fields.addAll({
        'provider': chosenProv,
        'mode': aiQuality,
        'workflow': selectedTool,
        'look': look,
        'aspect_ratio': effectiveAspect,
        'width': '$targetW',
        'height': '$targetH',
        'prompt': fullPrompt,
      });
      if (selSub.isNotEmpty) request.fields['sub_model'] = selSub;
      if (aiMediaFile != null) {
        final mediaBytes = await _resolveFileBytes(aiMediaFile!);
        if (mediaBytes == null) throw Exception('Imported media file could not be read.');
        request.files.add(http.MultipartFile.fromBytes('media', mediaBytes, filename: aiMediaFile!.name));
      }
      for (final ref in references) {
        final bytes = await _resolveFileBytes(ref);
        if (bytes == null) throw Exception('A reference image could not be read.');
        request.files.add(http.MultipartFile.fromBytes('references', bytes, filename: ref.name));
      }
      final streamed = await request.send().timeout(const Duration(minutes: 3));
      final response = await http.Response.fromStream(streamed);
      if (response.statusCode != 200) throw Exception(_extractErrorMessage(response, 'AI provider unavailable'));
      final data = jsonDecode(response.body) as Map<String, dynamic>;
      Uint8List? downloadedBytes;
      final dlPath = (data['download'] ?? data['image_url'] ?? data['video_url'] ?? data['url']) as String?;
      final isVideoOut = data['video_url'] != null ||
          (dlPath != null && RegExp(r'\.(mp4|mov|webm)(\?|$)', caseSensitive: false).hasMatch(dlPath));
      if (dlPath != null && dlPath.isNotEmpty && !isVideoOut) {
        final previewUri = dlPath.startsWith('/')
            ? _apiUri(dlPath).replace(queryParameters: {'preview': '1'})
            : Uri.tryParse(dlPath);
        if (previewUri == null) throw Exception('Invalid AI output URL returned by server.');
        final dlResp = await http.get(previewUri).timeout(const Duration(minutes: 2));
        if (dlResp.statusCode != 200) {
          throw Exception('Generated AI image could not be loaded (HTTP ${dlResp.statusCode}).');
        }
        final ct = (dlResp.headers['content-type'] ?? '').toLowerCase();
        if (ct.startsWith('text/html') || dlResp.bodyBytes.isEmpty) {
          throw Exception('Generated AI output returned unreadable data.');
        }
        if (!ct.startsWith('video/')) {
          downloadedBytes = dlResp.bodyBytes;
        }
      }
      double? outRatio;
      final rawOutW = data['width'];
      final rawOutH = data['height'];
      if (rawOutW is num && rawOutH is num && rawOutH > 0) {
        outRatio = rawOutW.toDouble() / rawOutH.toDouble();
      } else if (downloadedBytes != null) {
        outRatio = await _probeImageRatio(downloadedBytes);
      }
      final serverRatioLabel = (data['aspect_ratio'] as String?) ?? (data['detected_aspect_ratio'] as String?);
      if (mounted) {
        setState(() {
          aiOutputUrl = dlPath;
          aiOutputFilename = data['filename'] as String?;
          aiOutputMediaType = isVideoOut ? 'video' : 'image';
          if (outRatio != null) {
            aiNaturalRatio = outRatio;
            if (aiAspect == 'Original') {
              aiAspect = (serverRatioLabel != null && serverRatioLabel != 'Original')
                  ? serverRatioLabel
                  : _detectNearestRatioLabel(outRatio);
            }
          }
          if (downloadedBytes != null) {
            aiOutput = downloadedBytes;
            aiRevealTick++;
          } else if (isVideoOut) {
            aiOutput = null;
          }
          notice = (data['status'] as String?) ?? 'AI request completed.';
        });
      }
    } catch (error) { if (mounted) showNotice(_formatRequestError(error)); }
    finally { if (mounted) setState(() { isProcessing = false; activeLoadingWorkspace = -1; }); }
  }

  Future<void> downloadAI() async {
    Uint8List? bytesToSave = aiOutput;
    final isVideoOut = aiOutputMediaType == 'video';
    if (bytesToSave == null && aiOutputUrl != null && aiOutputUrl!.isNotEmpty) {
      try {
        final uri = aiOutputUrl!.startsWith('/') ? _apiUri(aiOutputUrl!) : Uri.parse(aiOutputUrl!);
        final resp = await http.get(uri).timeout(const Duration(minutes: 2));
        if (resp.statusCode == 200 && resp.bodyBytes.isNotEmpty) {
          bytesToSave = resp.bodyBytes;
        }
      } catch (err) {
        return showNotice('Could not download AI output: ${_formatRequestError(err)}');
      }
    }
    if (bytesToSave == null) return showNotice('No AI output is available yet.');
    final ext = isVideoOut ? 'mp4' : 'png';
    final path = await FilePicker.platform.saveFile(fileName: 'alphacut-ai-result.$ext', bytes: bytesToSave, type: FileType.custom, allowedExtensions: [ext]);
    if (path != null) {
      try {
        await writePlatformFileBytes(path, bytesToSave, requiredExt: ext);
      } catch (err) {
        if (mounted) showNotice('Could not write file: $err');
        return;
      }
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
      final uri = _apiUri('/api/nle/insert').replace(queryParameters: {'bridge': params['bridge'] ?? '', 'bridge_token': params['bridge_token'] ?? ''});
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
    return raw
        .whereType<Map<String, dynamic>>()
        .where((p) => internetConnected || p['source'] == 'local')
        .where((p) => (section == 'ai' && quality == 'Better') || (p['id'] != 'OpenRouter' && p['mode_tier'] != 'Better' && p['ai_mode_only'] != true))
        .toList();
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

  static const List<Map<String, dynamic>> _defaultManifestModels = [
    {
      'id': 'nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B',
      'label': 'NVIDIA-Nemotron-3.5-Bolt-E4B',
      'role': 'Fast · Local Single-GPU (~6.71 GiB)',
      'model_role': 'Fast',
      'approx_gib': 6.71,
      'weights_present': false,
      'status_badge': 'Weights not downloaded',
      'download_endpoint': '/api/nvidia/download',
    },
    {
      'id': 'nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1',
      'label': 'Llama-3.1-Nemotron-Nano-VL-8B-V1',
      'role': 'Better · Multimodal VL (~16.26 GiB)',
      'model_role': 'Better',
      'approx_gib': 16.26,
      'weights_present': false,
      'status_badge': 'Weights not downloaded',
      'download_endpoint': '/api/nvidia/download',
    },
  ];

  Widget _buildSubModelSheetRow(
    BuildContext ctx,
    String section,
    String provId,
    Map<String, dynamic> s,
    String selSubId, {
    bool allowSelect = true,
  }) {
    final sId = (s['id'] as String?) ?? '';
    final sLabel = (s['label'] as String?) ?? sId;
    final sRole = (s['role'] as String?) ?? '';
    final hasWeightsFlag = s.containsKey('weights_present');
    final weightsPresent = !hasWeightsFlag || (s['weights_present'] == true);
    final isDownloadingNow = nvDownloading && _nvDownloadingModels.contains(sId);
    final modelRole = s['model_role'] as String?;
    final approxGib = s['approx_gib'];
    final dlEndpoint = s['download_endpoint'] as String?;
    final statusBadge = weightsPresent
        ? ((s['status_badge'] as String?) ?? 'Installed locally')
        : (isDownloadingNow ? 'Downloading…' : ((s['status_badge'] as String?) ?? 'Weights not downloaded'));
    final isSel = allowSelect && sId == selSubId && weightsPresent;

    Widget chipBadge(String text, Color fg, Color bg, Color border) => Container(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
      decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(999), border: Border.all(color: border)),
      child: Text(text, style: StudioTheme.textStyle(fontSize: 8.5, fontWeight: FontWeight.w700, color: fg)),
    );

    return Padding(
      padding: const EdgeInsets.only(bottom: 5),
      child: InkWell(
        borderRadius: BorderRadius.circular(10),
        onTap: () {
          if (!weightsPresent && dlEndpoint != null) {
            Navigator.of(ctx).pop();
            _openNvidiaConfirmDialog(sId);
            return;
          }
          if (!allowSelect) return;
          _applyModelSelection(section, provId, sId);
          Navigator.of(ctx).pop();
        },
        child: Container(
          width: double.infinity,
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
          decoration: BoxDecoration(
            color: isSel ? const Color(0x1A12F1A8) : (weightsPresent ? const Color(0x0AFFFFFF) : const Color(0x0CF59E0B)),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: isSel ? const Color(0xAA12F1A8) : (weightsPresent ? const Color(0x1FFFFFFF) : const Color(0x47F59E0B))),
          ),
          child: Row(children: [
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(sLabel, overflow: TextOverflow.ellipsis, style: StudioTheme.textStyle(fontSize: 11, fontWeight: FontWeight.w600)),
                if (hasWeightsFlag || modelRole != null || approxGib != null) ...[
                  const SizedBox(height: 4),
                  Wrap(spacing: 4, runSpacing: 4, children: [
                    if (modelRole != null && modelRole.isNotEmpty)
                      chipBadge(modelRole, const Color(0xFF9CE7FF), const Color(0x1A61D9FF), const Color(0x4D61D9FF)),
                    if (approxGib != null)
                      chipBadge('~${(approxGib as num).toStringAsFixed(2)} GiB', const Color(0xFFD4D4D4), const Color(0x14FFFFFF), const Color(0x2EFFFFFF)),
                    chipBadge(
                      statusBadge,
                      weightsPresent ? const Color(0xFF6EF7C3) : (isDownloadingNow ? const Color(0xFF7DD3FC) : const Color(0xFFFCD34D)),
                      weightsPresent ? const Color(0x1E12F1A8) : (isDownloadingNow ? const Color(0x2238BDF8) : const Color(0x1EF59E0B)),
                      weightsPresent ? const Color(0x5512F1A8) : (isDownloadingNow ? const Color(0x5538BDF8) : const Color(0x66F59E0B)),
                    ),
                  ]),
                ] else if (s['mode_tier'] != null) ...[
                  const SizedBox(height: 4),
                  Wrap(spacing: 4, runSpacing: 4, children: [
                    chipBadge('${s['mode_tier']} Only', const Color(0xFF9CE7FF), const Color(0x1A61D9FF), const Color(0x4D61D9FF)),
                  ]),
                  if (sRole.isNotEmpty) Text(sRole, style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9.5)),
                ] else if (sRole.isNotEmpty)
                  Text(sRole, style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9.5)),
              ]),
            ),
            const SizedBox(width: 8),
            if (!weightsPresent && dlEndpoint != null)
              OutlinedButton.icon(
                onPressed: isDownloadingNow
                    ? null
                    : () {
                        Navigator.of(ctx).pop();
                        _openNvidiaConfirmDialog(sId);
                      },
                style: OutlinedButton.styleFrom(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 5),
                  minimumSize: Size.zero,
                  side: const BorderSide(color: Color(0x6612F1A8)),
                ),
                icon: const Icon(Icons.download_outlined, size: 12, color: Color(0xFF12F1A8)),
                label: Text(isDownloadingNow ? 'Downloading…' : 'Download', style: const TextStyle(fontSize: 9.5, color: Color(0xFFB9FFE7))),
              )
            else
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
  }

  Future<void> _openModelSelectorSheet(String section, String quality) async {
    await showDialog<void>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) {
          final providers = _availableProvidersFor(section, quality);
          final readyCount = providers.where((p) => p['weights_present'] != false).length;
          final (selProvId, selSubId) = _currentSelectionFor(section, quality);
          final activeProv = _resolveSelectedProvider(section, quality, selProvId);
          final subs = ((activeProv?['sub_models'] as List?) ?? const []).whereType<Map<String, dynamic>>().toList();
          final manifestSubs = ((availableModelsData?['nvidia_offline']?['sub_models'] as List?) ?? _defaultManifestModels)
              .whereType<Map<String, dynamic>>()
              .toList();
          return Dialog(
            backgroundColor: const Color(0xF5171717),
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(14),
              side: const BorderSide(color: Color(0x24FFFFFF)),
            ),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 440),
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
                        color: readyCount == 0 ? const Color(0x0DFFFFFF) : const Color(0x1F12F1A8),
                        borderRadius: BorderRadius.circular(999),
                        border: Border.all(color: readyCount == 0 ? const Color(0x22FFFFFF) : const Color(0x4712F1A8)),
                      ),
                      child: Text(
                        '$readyCount READY',
                        style: StudioTheme.textStyle(fontSize: 9, fontWeight: FontWeight.w700, color: readyCount == 0 ? const Color(0xFF929292) : const Color(0xFF12F1A8)),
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
                  Container(
                    width: double.infinity,
                    margin: const EdgeInsets.only(bottom: 10),
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                    decoration: BoxDecoration(
                      color: backendConnected ? const Color(0x1412F1A8) : const Color(0x14F59E0B),
                      borderRadius: BorderRadius.circular(10),
                      border: Border.all(color: backendConnected ? const Color(0x4412F1A8) : const Color(0x44F59E0B)),
                    ),
                    child: Row(children: [
                      Icon(
                        backendConnected ? Icons.cloud_done_outlined : Icons.cloud_off_outlined,
                        size: 14,
                        color: backendConnected ? const Color(0xFF12F1A8) : const Color(0xFFFCD34D),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          backendStatusMessage,
                          style: StudioTheme.textStyle(fontSize: 10, color: const Color(0xFFE5E5E5)),
                        ),
                      ),
                      const SizedBox(width: 6),
                      TextButton(
                        onPressed: syncingModels
                            ? null
                            : () async {
                                await _syncAvailableModels(forceLive: true, showFeedback: true);
                                if (ctx.mounted) setModalState(() {});
                              },
                        style: TextButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4), minimumSize: Size.zero),
                        child: Text(syncingModels ? 'Syncing…' : 'Retry', style: const TextStyle(fontSize: 10, color: Color(0xFF12F1A8))),
                      ),
                      TextButton(
                        onPressed: () {
                          Navigator.of(ctx).pop();
                          _openStudioMenu();
                        },
                        style: TextButton.styleFrom(padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4), minimumSize: Size.zero),
                        child: const Text('URL', style: TextStyle(fontSize: 10)),
                      ),
                    ]),
                  ),
                  if (providers.isEmpty) ...[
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
                    ),
                    const SizedBox(height: 12),
                    Text('NVIDIA OFFLINE (LOCAL WEIGHTS)', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, letterSpacing: 1.0)),
                    const SizedBox(height: 7),
                    ConstrainedBox(
                      constraints: const BoxConstraints(maxHeight: 190),
                      child: SingleChildScrollView(
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: manifestSubs
                              .map((s) => _buildSubModelSheetRow(ctx, section, 'NVIDIA Offline', s, '', allowSelect: section != 'ai'))
                              .toList(),
                        ),
                      ),
                    ),
                  ]
                  else ...[
                    Text('AVAILABLE PROVIDERS', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, letterSpacing: 1.0)),
                    const SizedBox(height: 7),
                    Wrap(
                      spacing: 6,
                      runSpacing: 6,
                      children: providers.map((p) {
                        final id = (p['id'] as String?) ?? '';
                        final selected = id == activeProv?['id'];
                        final missing = p['weights_present'] == false;
                        return ChoiceChip(
                          label: Text(p['default'] == true ? '$id · Default' : (missing ? '$id · Not downloaded' : id), style: const TextStyle(fontSize: 10.5)),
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
                        constraints: const BoxConstraints(maxHeight: 220),
                        child: SingleChildScrollView(
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: subs
                                .map((s) => _buildSubModelSheetRow(ctx, section, (activeProv?['id'] as String?) ?? '', s, selSubId))
                                .toList(),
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
    final missingWeights = ready && (prov['weights_present'] == false || sub?['weights_present'] == false);
    final suffixTag = usingOfflineCatalog && prov?['source'] != 'local' ? ' · Catalog' : '';
    final buttonText = !ready
        ? 'No models ready'
        : (missingWeights
            ? '${prov['label']}${sub != null ? ' · ${sub['label']} (Weights not downloaded)' : ' (Weights not downloaded)'}'
            : '${prov['label']}${sub != null ? ' · ${sub['label']}$suffixTag' : suffixTag}');
    final Color dotColor = !ready
        ? const Color(0xFF6B7280)
        : (missingWeights || usingOfflineCatalog ? const Color(0xFFF59E0B) : const Color(0xFF12F1A8));
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(mainAxisSize: MainAxisSize.min, children: [
        Text(labelTitle, style: const TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)),
        const SizedBox(width: 8),
        Text(
          backendConnected ? '● Backend Connected' : (usingOfflineCatalog ? '● Offline Catalog' : '● Connecting…'),
          style: TextStyle(
            color: backendConnected ? const Color(0xFF12F1A8) : const Color(0xFFFCD34D),
            fontSize: 9,
            fontWeight: FontWeight.w600,
          ),
        ),
        const SizedBox(width: 4),
        InkWell(
          onTap: syncingModels ? null : () => _syncAvailableModels(forceLive: true, showFeedback: true),
          borderRadius: BorderRadius.circular(6),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 2),
            child: Text(
              syncingModels ? 'Syncing…' : 'Retry',
              style: const TextStyle(color: Color(0xFF12F1A8), fontSize: 9, fontWeight: FontWeight.w600),
            ),
          ),
        ),
      ]),
      const SizedBox(height: 7),
      InkWell(
        borderRadius: BorderRadius.circular(10),
        onTap: () => _openModelSelectorSheet(section, quality),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          decoration: BoxDecoration(
            color: const Color(0xEB171717),
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: !ready ? const Color(0x24FFFFFF) : (missingWeights ? const Color(0x55F59E0B) : const Color(0x5512F1A8))),
          ),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Container(
              width: 7,
              height: 7,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: dotColor,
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
    _responsivePair(compact, _uploadPanel('IMAGE INPUT', imageFile?.name ?? 'Drop your image here', 'png · jpg · webp · video', 'MAX 25 MB', pickImage), _previewPanel('CANVAS PREVIEW', 'Before / After', imageFile == null ? 'Upload an image to preview your cutout' : (imageOutput == null ? 'Original loaded · ready to process' : 'Background removed'), imageAspect, (v) => setState(() => imageAspect = v), naturalRatio: imageNaturalRatio, beforeBytes: imageBytes ?? imageFile?.bytes, previewBytes: imageOutput, backdrop: imageBackdrop, isLoading: isProcessing && activeLoadingWorkspace == 0, loadingCaption: imageQuality == 'Upscale / Clean' ? 'Enhancing & removing background…' : 'Processing frame…', revealTick: imageRevealTick)),
    const SizedBox(height: 14),
    _actionRow(
      compact,
      'Remove Background',
      'Download PNG',
      processImage,
      downloadImage,
      secondaryEnabled: imageOutput != null,
      extraLabel: 'Upscale / Clean',
      onExtra: upscaleImage,
      extraEnabled: imageFile != null,
    ),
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
    _responsivePair(compact, _uploadPanel('VIDEO INPUT', videoFile?.name ?? 'Drop your video here', 'png · jpg · webp · video', 'STRICTLY UNDER 50 MB', pickVideo), _previewPanel('VIDEO CANVAS', 'Before / After', videoFile == null ? 'Choose a clip under 50 MB' : (videoValidated ? 'Validated · frame matting not enabled' : 'Clip selected · ready to validate'), videoAspect, (v) => setState(() => videoAspect = v), naturalRatio: videoNaturalRatio, video: true, videoLoaded: videoFile != null, videoPlaying: videoPlaying, onToggleVideoPlay: videoFile != null ? () => setState(() {
      videoPlaying = !videoPlaying;
      notice = videoPlaying ? 'Playing video preview.' : 'Paused video preview.';
    }) : null, beforeBytes: videoPreviewFrameBytes, backdrop: videoBackdrop, isLoading: isProcessing && activeLoadingWorkspace == 1, loadingCaption: videoQuality == 'Upscale / Clean' ? 'Enhancing video frame…' : 'Processing frame…', revealTick: videoRevealTick)),
    const SizedBox(height: 14),
    _actionRow(compact, 'Remove Background', 'Download Alpha', validateVideo, () => showNotice('Alpha video export is not implemented yet.'), secondaryEnabled: false),
  ]);
  }

  Widget _aiWorkspace(bool compact) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
    _sectionTitle('AI CREATIVE WORKSPACE', 'Direct the next frame', '●  MULTI-PROVIDER'),
    _responsivePair(compact, _aiControls(), _previewPanel('CREATIVE CANVAS', 'Before / After', 'Your creative result will appear here', aiAspect, (v) => setState(() => aiAspect = v), naturalRatio: aiNaturalRatio, video: aiMediaType == 'video', videoLoaded: aiMediaType == 'video' && aiMediaFile != null, tall: true, showAspectDropdown: true, beforeBytes: aiMediaBytes ?? primaryReferenceBytes ?? (references.isNotEmpty ? references.first.bytes : null), previewBytes: aiOutput, backdrop: 'Alpha', isLoading: isProcessing && activeLoadingWorkspace == 2, loadingCaption: 'Generating preview…', revealTick: aiRevealTick)),
    const SizedBox(height: 14),
    Align(
      alignment: Alignment.centerRight,
      child: OutlinedButton.icon(
        onPressed: (aiOutput != null || aiOutputUrl != null) ? downloadAI : null,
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
    double? naturalRatio,
    bool video = false,
    bool videoLoaded = false,
    bool videoPlaying = false,
    VoidCallback? onToggleVideoPlay,
    bool tall = false,
    bool showAspectDropdown = true,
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
          naturalRatio: naturalRatio,
          video: video,
          videoLoaded: videoLoaded,
          videoPlaying: videoPlaying,
          onToggleVideoPlay: onToggleVideoPlay,
          tall: tall,
          showAspectDropdown: showAspectDropdown,
          beforeBytes: beforeBytes,
          previewBytes: previewBytes,
          backdrop: backdrop,
          isLoading: isLoading,
          loadingCaption: loadingCaption,
          revealTick: revealTick,
        ),
      );

  Widget _actionRow(
    bool compact,
    String primary,
    String secondary,
    VoidCallback onPrimary,
    VoidCallback onSecondary, {
    bool secondaryEnabled = true,
    String? extraLabel,
    VoidCallback? onExtra,
    bool extraEnabled = true,
  }) =>
      Wrap(alignment: WrapAlignment.spaceBetween, runSpacing: 10, spacing: 10, children: [
        Wrap(spacing: 10, runSpacing: 10, children: [
          FilledButton.icon(onPressed: isProcessing ? null : onPrimary, icon: const Icon(Icons.auto_awesome, size: 16), label: Text(primary)),
          if (extraLabel != null && onExtra != null)
            OutlinedButton.icon(
              onPressed: (isProcessing || !extraEnabled) ? null : onExtra,
              icon: const Icon(Icons.auto_fix_high_outlined, size: 16),
              label: Text(extraLabel),
            ),
        ]),
        OutlinedButton.icon(onPressed: secondaryEnabled ? onSecondary : null, icon: const Icon(Icons.download_outlined, size: 16), label: Text(secondary)),
      ]);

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
      Row(children: [
        const Expanded(child: Text('IMPORT IMAGE OR VIDEO', style: TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1))),
        TextButton.icon(onPressed: isProcessing ? null : pickAiMedia, icon: const Icon(Icons.add_photo_alternate_outlined, size: 15), label: const Text('Import Image or Video')),
      ]),
      if (aiMediaError != null) ...[
        const SizedBox(height: 4),
        Text(aiMediaError!, style: const TextStyle(color: Color(0xFFFF8F8F), fontSize: 10)),
      ],
      if (aiMediaFile != null) ...[
        const SizedBox(height: 4),
        Chip(
          label: Text('${aiMediaType == 'video' ? 'Video' : 'Image'}: ${aiMediaFile!.name}', overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 10)),
          onDeleted: isProcessing ? null : _clearAiMedia,
        ),
      ],
      const SizedBox(height: 8),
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
  Widget _footer(bool compact) => Padding(padding: const EdgeInsets.symmetric(vertical: 16), child: Row(children: [const Text('ALPHACUT AI STUDIO · 0.3.1 beta', style: TextStyle(color: Color(0xFF777777), fontSize: 8, letterSpacing: 1)), const Spacer(), if (!compact) const Text('LOCAL-FIRST  ·  PRIVATE BY DEFAULT', style: TextStyle(color: Color(0xFF777777), fontSize: 8, letterSpacing: 1))]));
}

class _PreviewStageCard extends StatefulWidget {
  const _PreviewStageCard({
    required this.kicker,
    required this.title,
    required this.emptyText,
    required this.aspect,
    required this.onAspect,
    this.naturalRatio,
    required this.video,
    this.videoLoaded = false,
    this.videoPlaying = false,
    this.onToggleVideoPlay,
    required this.tall,
    this.showAspectDropdown = true,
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
  final double? naturalRatio;
  final bool video;
  final bool videoLoaded;
  final bool videoPlaying;
  final VoidCallback? onToggleVideoPlay;
  final bool tall;
  final bool showAspectDropdown;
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

  static const List<String> _aspectOptions = ['Original', '1:1', '16:9', '9:16', '4:5', '5:4', '4:3', '3:4'];
  static const Map<String, double> _aspectValues = {
    '1:1': 1.0,
    '16:9': 16 / 9,
    '9:16': 9 / 16,
    '4:5': 4 / 5,
    '5:4': 5 / 4,
    '4:3': 4 / 3,
    '3:4': 3 / 4,
  };

  double? _resolveEffectiveRatio() {
    if (widget.aspect != 'Original' && _aspectValues.containsKey(widget.aspect)) {
      return _aspectValues[widget.aspect];
    }
    return widget.naturalRatio;
  }

  Widget _buildMemoryImage(Uint8List bytes, BoxFit fit, String fallbackLabel) => Image.memory(
        bytes,
        fit: fit,
        gaplessPlayback: true,
        errorBuilder: (_, __, ___) => Center(
          child: Padding(
            padding: const EdgeInsets.all(12),
            child: Column(mainAxisSize: MainAxisSize.min, children: [
              const Icon(Icons.broken_image_outlined, size: 28, color: Color(0xFFFF8F8F)),
              const SizedBox(height: 8),
              Text(fallbackLabel, textAlign: TextAlign.center, style: const TextStyle(color: Color(0xFFB5B5B5), fontSize: 11)),
            ]),
          ),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final stageHeight = widget.tall ? 340.0 : 190.0;
    final hasAfter = widget.previewBytes != null;
    final hasBefore = widget.beforeBytes != null;
    final effectiveRatio = _resolveEffectiveRatio();
    final hasMediaFrame = effectiveRatio != null && (hasBefore || hasAfter || widget.videoLoaded || widget.aspect != 'Original');
    final frameFit = hasMediaFrame ? BoxFit.cover : BoxFit.contain;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(widget.kicker, style: const TextStyle(color: Color(0xFF929292), fontSize: 9, letterSpacing: 1.1)),
            const SizedBox(height: 5),
            Text(widget.title, style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 13)),
          ]),
        ),
        if (widget.showAspectDropdown)
          DropdownButton<String>(
            value: _aspectOptions.contains(widget.aspect) ? widget.aspect : 'Original',
            underline: const SizedBox(),
            items: _aspectOptions
                .map((v) => DropdownMenuItem(value: v, child: Text(v, style: const TextStyle(fontSize: 11))))
                .toList(),
            onChanged: (v) {
              if (v != null) widget.onAspect(v);
            },
          )
        else
          Text('AI MODE', style: StudioTheme.textStyle(color: const Color(0xFF929292), fontSize: 9, fontWeight: FontWeight.w600, letterSpacing: 1.0)),
      ]),
      Padding(
        padding: const EdgeInsets.symmetric(vertical: 14),
        child: SizedBox(
          height: widget.tall
              ? (hasMediaFrame && effectiveRatio < 0.9 ? 360.0 : 312.0)
              : (hasMediaFrame && effectiveRatio < 0.9 ? 290.0 : 162.0),
          child: LayoutBuilder(builder: (context, outerConstraints) {
            final maxW = outerConstraints.maxWidth.isFinite ? outerConstraints.maxWidth : 460.0;
            final maxH = outerConstraints.maxHeight.isFinite ? outerConstraints.maxHeight : (stageHeight - 28.0);
            var boxW = maxW;
            var boxH = maxH;
            if (hasMediaFrame) {
              boxH = boxW / effectiveRatio;
              if (boxH > maxH) {
                boxH = maxH;
                boxW = boxH * effectiveRatio;
              }
              boxW = boxW.clamp(96.0, maxW);
              boxH = boxH.clamp(96.0, maxH);
            }
            return Center(
              child: SizedBox(
                width: boxW,
                height: boxH,
                child: Container(
                  width: double.infinity,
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
                              _buildMemoryImage(widget.beforeBytes!, frameFit, 'Original preview could not be decoded.'),
                              ClipRect(
                                clipper: _AfterRevealClipper(_split),
                                child: Container(
                                  color: _backdropFill(),
                                  child: Stack(fit: StackFit.expand, children: [
                                    if (widget.backdrop == 'Alpha') const CustomPaint(painter: _CheckerPainter()),
                                    _buildMemoryImage(widget.previewBytes!, frameFit, 'Processed output could not be decoded.'),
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
                              _buildMemoryImage(widget.previewBytes!, frameFit, 'Processed output could not be decoded.'),
                            ]),
                          )
                        else if (hasBefore)
                          Stack(fit: StackFit.expand, children: [
                            _buildMemoryImage(widget.beforeBytes!, frameFit, 'Uploaded image preview could not be decoded.'),
                            if (widget.video && widget.videoLoaded && widget.onToggleVideoPlay != null)
                              Center(
                                child: IconButton(
                                  tooltip: widget.videoPlaying ? 'Pause' : 'Play',
                                  onPressed: widget.onToggleVideoPlay,
                                  icon: Icon(widget.videoPlaying ? Icons.pause : Icons.play_arrow, color: Theme.of(context).colorScheme.primary, size: 28),
                                  style: IconButton.styleFrom(
                                    backgroundColor: const Color(0xB3080808),
                                    side: BorderSide(color: Theme.of(context).colorScheme.primary.withValues(alpha: 0.45)),
                                  ),
                                ),
                              ),
                          ])
                        else
                          Center(
                            child: Column(mainAxisSize: MainAxisSize.min, children: [
                              if (widget.video && widget.videoLoaded && widget.onToggleVideoPlay != null)
                                IconButton(
                                  tooltip: widget.videoPlaying ? 'Pause' : 'Play',
                                  onPressed: widget.onToggleVideoPlay,
                                  icon: Icon(widget.videoPlaying ? Icons.pause : Icons.play_arrow, color: Theme.of(context).colorScheme.primary, size: 28),
                                  style: IconButton.styleFrom(
                                    backgroundColor: const Color(0xB3080808),
                                    side: BorderSide(color: Theme.of(context).colorScheme.primary.withValues(alpha: 0.45)),
                                  ),
                                )
                              else
                                Icon(widget.video ? Icons.play_circle_outline : Icons.image_outlined, color: Theme.of(context).colorScheme.primary, size: 30),
                              if (widget.video && widget.videoLoaded && widget.onToggleVideoPlay == null) ...[
                                const SizedBox(height: 10),
                                Text('Video imported · ${widget.aspect} frame ready', textAlign: TextAlign.center, style: const TextStyle(color: Color(0xFFD9D9D9), fontSize: 11)),
                              ] else if (!(widget.video && widget.videoLoaded)) ...[
                                const SizedBox(height: 10),
                                Text(widget.emptyText, textAlign: TextAlign.center, style: const TextStyle(color: Color(0xFF929292), fontSize: 10)),
                              ],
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
            );
          }),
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
