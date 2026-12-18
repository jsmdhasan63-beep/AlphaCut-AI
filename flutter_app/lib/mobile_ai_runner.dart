import 'dart:convert';
import 'dart:typed_data';
import 'package:http/http.dart' as http;

class MobileAiResult {
  const MobileAiResult({
    required this.provider,
    required this.model,
    this.imageBytes,
    this.directive,
    this.status,
  });

  final String provider;
  final String model;
  final Uint8List? imageBytes;
  final String? directive;
  final String? status;
}

class MobileAiRunner {
  static String _openAiSize(int width, int height) {
    if (width > height) return '1536x1024';
    if (height > width) return '1024x1536';
    return '1024x1024';
  }

  static String _keyFor(Map<String, String> keys, String providerId) {
    switch (providerId.toLowerCase().trim()) {
      case 'openai':
        return (keys['openai'] ?? '').trim();
      case 'gemini':
        return (keys['gemini'] ?? '').trim();
      case 'aiml':
        return (keys['aiml'] ?? '').trim();
      case 'bria':
        return (keys['bria'] ?? '').trim();
      case 'groq':
        return (keys['groq'] ?? '').trim();
      case 'openrouter':
        return (keys['openrouter'] ?? '').trim();
      case 'nvidia nim':
        return (keys['nvidia_nim'] ?? '').trim();
      default:
        return '';
    }
  }

  static List<String> configuredProviders(Map<String, String> keys, {required String mode}) {
    final order = mode == 'Better'
        ? const ['Bria', 'OpenRouter', 'Gemini', 'OpenAI', 'AIML', 'NVIDIA NIM', 'Groq']
        : const ['Gemini', 'OpenAI', 'AIML', 'Groq', 'NVIDIA NIM'];
    return order.where((p) => _keyFor(keys, p).isNotEmpty).toList();
  }

  static Future<MobileAiResult> runDirect({
    required String provider,
    required String mode,
    required String workflow,
    required String prompt,
    required String subModel,
    required String aspectRatio,
    required int width,
    required int height,
    required List<Uint8List> references,
    required Map<String, String> keys,
  }) async {
    final reqLower = provider.toLowerCase().trim();
    if (reqLower == 'openrouter' && mode != 'Better') {
      throw Exception('OpenRouter runs strictly in AI Mode Better tier and cannot be used in Fast mode.');
    }

    final candidates = <String>[];
    if (reqLower.isNotEmpty && reqLower != 'auto') {
      candidates.add(provider);
    }
    for (final p in configuredProviders(keys, mode: mode)) {
      if (!candidates.any((c) => c.toLowerCase() == p.toLowerCase())) {
        candidates.add(p);
      }
    }

    final errors = <String>[];
    String? directive;

    for (final cand in candidates) {
      final key = _keyFor(keys, cand);
      if (key.isEmpty) {
        if (reqLower == cand.toLowerCase()) {
          errors.add('$cand API key not saved in Studio Menu');
        }
        continue;
      }
      try {
        switch (cand.toLowerCase()) {
          case 'gemini':
            return await _runGemini(
              apiKey: key,
              prompt: prompt,
              subModel: subModel,
              references: references,
            );
          case 'openai':
            return await _runOpenAi(
              apiKey: key,
              mode: mode,
              prompt: prompt,
              subModel: subModel,
              width: width,
              height: height,
              references: references,
            );
          case 'aiml':
            return await _runAiml(
              apiKey: key,
              mode: mode,
              prompt: prompt,
              subModel: subModel,
              width: width,
              height: height,
              references: references,
            );
          case 'openrouter':
            final res = await _runOpenRouter(
              apiKey: key,
              workflow: workflow,
              prompt: prompt,
              subModel: subModel,
              references: references,
            );
            if (res.imageBytes != null) return res;
            directive ??= res.directive;
            break;
          case 'bria':
            return await _runBria(
              apiKey: key,
              workflow: workflow,
              prompt: prompt,
              aspectRatio: aspectRatio,
              references: references,
            );
          case 'groq':
            directive ??= await _runChatDirective(
              url: 'https://api.groq.com/openai/v1/chat/completions',
              apiKey: key,
              model: subModel.isNotEmpty ? subModel : 'meta-llama/llama-4-scout-17b-16e-instruct',
              prompt: 'Workflow: $workflow. Mode: $mode. Refine creative direction concisely: $prompt',
              references: references,
            );
            break;
          case 'nvidia nim':
            final res = await _runChatOrImageNim(
              apiKey: key,
              mode: mode,
              workflow: workflow,
              prompt: prompt,
              subModel: subModel,
              references: references,
            );
            if (res.imageBytes != null) return res;
            directive ??= res.directive;
            break;
        }
      } catch (e) {
        errors.add('$cand: ${e.toString().replaceFirst('Exception: ', '')}');
      }
    }

    if (directive != null && directive.isNotEmpty && references.isEmpty) {
      return MobileAiResult(
        provider: candidates.firstWhere((_) => true, orElse: () => 'AI'),
        model: subModel.isNotEmpty ? subModel : 'directive',
        directive: directive,
        status: 'Creative direction generated on mobile: $directive',
      );
    }

    if (errors.isEmpty) {
      throw Exception(
        'No mobile API keys configured. Open Studio Menu (⋮) → Standalone API Keys to add Gemini, OpenAI, Bria, AIML, OpenRouter, Groq, or NVIDIA NIM, or connect to your PC backend.',
      );
    }
    throw Exception(errors.join(' · '));
  }

  static Future<MobileAiResult> _runGemini({
    required String apiKey,
    required String prompt,
    required String subModel,
    required List<Uint8List> references,
  }) async {
    final model = subModel.isNotEmpty && !subModel.startsWith('Smart Route') ? subModel : 'gemini-2.5-flash-image';
    final uri = Uri.parse('https://generativelanguage.googleapis.com/v1beta/models/$model:generateContent');
    final parts = <Map<String, dynamic>>[
      {'text': prompt},
      for (final ref in references.take(4))
        {
          'inlineData': {'mimeType': 'image/png', 'data': base64Encode(ref)}
        },
    ];
    final resp = await http
        .post(
          uri,
          headers: {'x-goog-api-key': apiKey, 'Content-Type': 'application/json'},
          body: jsonEncode({
            'contents': [
              {'parts': parts}
            ],
            'generationConfig': {
              'responseModalities': ['IMAGE', 'TEXT']
            },
          }),
        )
        .timeout(const Duration(seconds: 75));
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: ${_shortBody(resp.body)}');
    }
    final body = jsonDecode(resp.body) as Map<String, dynamic>;
    for (final cand in (body['candidates'] as List? ?? const [])) {
      final cParts = ((cand as Map?)?['content'] as Map?)?['parts'] as List? ?? const [];
      for (final part in cParts) {
        final inline = (part as Map?)?['inlineData'] ?? part?['inline_data'];
        if (inline is Map && inline['data'] is String) {
          final bytes = base64Decode(inline['data'] as String);
          if (bytes.isNotEmpty) {
            return MobileAiResult(provider: 'Gemini', model: model, imageBytes: bytes);
          }
        }
      }
    }
    throw Exception('Gemini returned no image output.');
  }

  static Future<MobileAiResult> _runOpenAi({
    required String apiKey,
    required String mode,
    required String prompt,
    required String subModel,
    required int width,
    required int height,
    required List<Uint8List> references,
  }) async {
    final model = subModel.isNotEmpty && !subModel.startsWith('Smart Route')
        ? subModel
        : (mode == 'Better' ? 'gpt-image-1' : 'gpt-image-1-mini');
    final size = _openAiSize(width, height);
    late http.Response resp;
    if (references.isNotEmpty) {
      final req = http.MultipartRequest('POST', Uri.parse('https://api.openai.com/v1/images/edits'));
      req.headers['Authorization'] = 'Bearer $apiKey';
      req.fields.addAll({'model': model, 'prompt': prompt, 'n': '1', 'size': size});
      for (var i = 0; i < references.length && i < 4; i++) {
        req.files.add(http.MultipartFile.fromBytes('image[]', references[i], filename: 'ref_$i.png'));
      }
      final streamed = await req.send().timeout(const Duration(seconds: 75));
      resp = await http.Response.fromStream(streamed);
    } else {
      final payload = <String, dynamic>{
        'model': model,
        'prompt': prompt,
        'n': 1,
        'size': size,
        if (mode == 'Better') 'quality': 'high',
      };
      resp = await http
          .post(
            Uri.parse('https://api.openai.com/v1/images/generations'),
            headers: {'Authorization': 'Bearer $apiKey', 'Content-Type': 'application/json'},
            body: jsonEncode(payload),
          )
          .timeout(const Duration(seconds: 75));
    }
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: ${_shortBody(resp.body)}');
    }
    final data = (jsonDecode(resp.body) as Map<String, dynamic>)['data'] as List? ?? const [];
    final item = data.isNotEmpty ? data.first as Map<String, dynamic> : const <String, dynamic>{};
    if (item['b64_json'] is String) {
      return MobileAiResult(provider: 'OpenAI', model: model, imageBytes: base64Decode(item['b64_json'] as String));
    }
    if (item['url'] is String) {
      final dl = await http.get(Uri.parse(item['url'] as String)).timeout(const Duration(seconds: 45));
      if (dl.statusCode == 200 && dl.bodyBytes.isNotEmpty) {
        return MobileAiResult(provider: 'OpenAI', model: model, imageBytes: dl.bodyBytes);
      }
    }
    throw Exception('OpenAI returned no image payload.');
  }

  static Future<MobileAiResult> _runAiml({
    required String apiKey,
    required String mode,
    required String prompt,
    required String subModel,
    required int width,
    required int height,
    required List<Uint8List> references,
  }) async {
    final model = subModel.isNotEmpty && !subModel.startsWith('Smart Route')
        ? subModel
        : (mode == 'Better' ? 'flux-pro/v1.1' : 'flux/schnell');
    final payload = <String, dynamic>{
      'model': model,
      'prompt': prompt,
      'n': 1,
      'image_size': {'width': width, 'height': height},
      if (references.isNotEmpty) 'image_url': 'data:image/png;base64,${base64Encode(references.first)}',
    };
    final resp = await http
        .post(
          Uri.parse('https://api.aimlapi.com/v1/images/generations'),
          headers: {'Authorization': 'Bearer $apiKey', 'Content-Type': 'application/json'},
          body: jsonEncode(payload),
        )
        .timeout(const Duration(seconds: 75));
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: ${_shortBody(resp.body)}');
    }
    final body = jsonDecode(resp.body) as Map<String, dynamic>;
    final list = (body['data'] ?? body['images']) as List? ?? const [];
    final item = list.isNotEmpty ? list.first as Map<String, dynamic> : const <String, dynamic>{};
    if (item['b64_json'] is String) {
      return MobileAiResult(provider: 'AIML', model: model, imageBytes: base64Decode(item['b64_json'] as String));
    }
    if (item['url'] is String) {
      final dl = await http.get(Uri.parse(item['url'] as String)).timeout(const Duration(seconds: 45));
      if (dl.statusCode == 200 && dl.bodyBytes.isNotEmpty) {
        return MobileAiResult(provider: 'AIML', model: model, imageBytes: dl.bodyBytes);
      }
    }
    throw Exception('AIML returned no image payload.');
  }

  static Future<MobileAiResult> _runOpenRouter({
    required String apiKey,
    required String workflow,
    required String prompt,
    required String subModel,
    required List<Uint8List> references,
  }) async {
    final model = subModel.isNotEmpty && !subModel.startsWith('Smart Route') ? subModel : 'google/gemini-2.5-flash-image-preview';
    final content = references.isEmpty
        ? 'Workflow: $workflow. Mode: Better. Generate or refine high-precision visual output: $prompt'
        : [
            {'type': 'text', 'text': 'Workflow: $workflow. Mode: Better. $prompt'},
            for (final ref in references.take(4))
              {
                'type': 'image_url',
                'image_url': {'url': 'data:image/png;base64,${base64Encode(ref)}'}
              },
          ];
    final headers = {
      'Authorization': 'Bearer $apiKey',
      'Content-Type': 'application/json',
      'Accept': 'application/json',
      'X-Title': 'AlphaCut AI Studio',
    };
    var resp = await http
        .post(
          Uri.parse('https://openrouter.ai/api/v1/chat/completions'),
          headers: headers,
          body: jsonEncode({
            'model': model,
            'messages': [
              {'role': 'user', 'content': content}
            ],
            'modalities': ['image', 'text'],
            'max_tokens': 384,
            'temperature': 0.4,
          }),
        )
        .timeout(const Duration(seconds: 75));
    if (resp.statusCode == 400 && resp.body.toLowerCase().contains('modalit')) {
      resp = await http
          .post(
            Uri.parse('https://openrouter.ai/api/v1/chat/completions'),
            headers: headers,
            body: jsonEncode({
              'model': model,
              'messages': [
                {'role': 'user', 'content': content}
              ],
              'max_tokens': 384,
              'temperature': 0.4,
            }),
          )
          .timeout(const Duration(seconds: 75));
    }
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: ${_shortBody(resp.body)}');
    }
    final body = jsonDecode(resp.body) as Map<String, dynamic>;
    final choices = body['choices'] as List? ?? const [];
    final msg = choices.isNotEmpty ? (choices.first as Map)['message'] as Map? : null;
    for (final imgItem in (msg?['images'] as List? ?? const [])) {
      final url = ((imgItem as Map?)?['image_url'] as Map?)?['url'] as String?;
      if (url == null || url.isEmpty) continue;
      if (url.startsWith('data:image/') && url.contains(';base64,')) {
        return MobileAiResult(provider: 'OpenRouter', model: model, imageBytes: base64Decode(url.split(';base64,').last));
      }
      if (url.startsWith('https://')) {
        final dl = await http.get(Uri.parse(url)).timeout(const Duration(seconds: 45));
        if (dl.statusCode == 200 && dl.bodyBytes.isNotEmpty) {
          return MobileAiResult(provider: 'OpenRouter', model: model, imageBytes: dl.bodyBytes);
        }
      }
    }
    final txt = _extractChoiceText(msg);
    return MobileAiResult(provider: 'OpenRouter', model: model, directive: txt);
  }

  static Future<MobileAiResult> _runBria({
    required String apiKey,
    required String workflow,
    required String prompt,
    required String aspectRatio,
    required List<Uint8List> references,
  }) async {
    final headers = {'api_token': apiKey, 'Content-Type': 'application/json'};
    late String endpoint;
    late Map<String, dynamic> payload;
    var model = 'FIBO2';
    if (workflow == 'Upscale & Enhance' && references.isNotEmpty) {
      endpoint = 'https://engine.prod.bria-api.com/v2/image/upscale/exact';
      payload = {'image': base64Encode(references.first), 'model': 'FIBO2', 'upscale_factor': 2.0, 'preserve_alpha': true, 'sync': false};
    } else if (references.isNotEmpty && workflow == 'Smart Edit & Multi-Ref') {
      endpoint = 'https://engine.prod.bria-api.com/v2/image/edit';
      payload = {'images': references.take(4).map(base64Encode).toList(), 'instruction': prompt};
      model = 'fibo-2-edit';
    } else {
      endpoint = 'https://engine.prod.bria-api.com/v2/image/generate';
      payload = {
        'prompt': prompt,
        'model_version': 'FIBO2',
        'aspect_ratio': aspectRatio == 'Original' ? '1:1' : aspectRatio,
        'sync': false,
        if (references.isNotEmpty) 'images': [base64Encode(references.first)],
      };
    }
    final resp = await http.post(Uri.parse(endpoint), headers: headers, body: jsonEncode(payload)).timeout(const Duration(seconds: 60));
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: ${_shortBody(resp.body)}');
    }
    final body = jsonDecode(resp.body) as Map<String, dynamic>;
    var resultUrl = ((body['result'] is Map ? (body['result'] as Map)['image_url'] : null) ?? body['result_url'] ?? body['image_url'])?.toString();
    if ((resultUrl == null || resultUrl.isEmpty) && body['status_url'] is String) {
      final statusUri = Uri.parse(body['status_url'] as String);
      for (var i = 0; i < 30; i++) {
        await Future<void>.delayed(const Duration(seconds: 2));
        final poll = await http.get(statusUri, headers: headers).timeout(const Duration(seconds: 20));
        if (poll.statusCode == 200) {
          final pBody = jsonDecode(poll.body) as Map<String, dynamic>;
          final st = (pBody['status'] ?? '').toString().toUpperCase();
          if (st == 'COMPLETED') {
            resultUrl = (pBody['result'] as Map?)?['image_url']?.toString();
            break;
          }
          if (st == 'FAILED' || st == 'ERROR' || st == 'CANCELLED') {
            throw Exception('Bria job $st');
          }
        }
      }
    }
    if (resultUrl == null || resultUrl.isEmpty) throw Exception('Bria returned no output image URL.');
    final dl = await http.get(Uri.parse(resultUrl)).timeout(const Duration(seconds: 45));
    if (dl.statusCode != 200 || dl.bodyBytes.isEmpty) throw Exception('Bria image download failed (HTTP ${dl.statusCode}).');
    return MobileAiResult(provider: 'Bria', model: model, imageBytes: dl.bodyBytes);
  }

  static Future<String> _runChatDirective({
    required String url,
    required String apiKey,
    required String model,
    required String prompt,
    required List<Uint8List> references,
  }) async {
    final content = references.isEmpty
        ? prompt
        : [
            {'type': 'text', 'text': prompt},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,${base64Encode(references.first)}'}},
          ];
    final resp = await http
        .post(
          Uri.parse(url),
          headers: {'Authorization': 'Bearer $apiKey', 'Content-Type': 'application/json'},
          body: jsonEncode({
            'model': model,
            'messages': [
              {'role': 'user', 'content': content}
            ],
            'max_tokens': 240,
            'temperature': 0.4,
          }),
        )
        .timeout(const Duration(seconds: 35));
    if (resp.statusCode < 200 || resp.statusCode >= 300) {
      throw Exception('HTTP ${resp.statusCode}: ${_shortBody(resp.body)}');
    }
    final body = jsonDecode(resp.body) as Map<String, dynamic>;
    final choices = body['choices'] as List? ?? const [];
    final msg = choices.isNotEmpty ? (choices.first as Map)['message'] as Map? : null;
    return _extractChoiceText(msg) ?? prompt;
  }

  static Future<MobileAiResult> _runChatOrImageNim({
    required String apiKey,
    required String mode,
    required String workflow,
    required String prompt,
    required String subModel,
    required List<Uint8List> references,
  }) async {
    final model = subModel.isNotEmpty && !subModel.startsWith('Smart Route')
        ? subModel
        : (mode == 'Better' ? 'nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1' : 'nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B');
    final txt = await _runChatDirective(
      url: 'https://integrate.api.nvidia.com/v1/chat/completions',
      apiKey: apiKey,
      model: model,
      prompt: 'Workflow: $workflow. Mode: $mode. Analyze or refine visual specification: $prompt',
      references: references,
    );
    return MobileAiResult(provider: 'NVIDIA NIM', model: model, directive: txt);
  }

  static String? _extractChoiceText(Map? msg) {
    final c = msg?['content'];
    if (c is String) return c.trim();
    if (c is List) {
      return c.whereType<Map>().map((p) => (p['text'] ?? '').toString().trim()).where((s) => s.isNotEmpty).join(' ');
    }
    return null;
  }

  static String _shortBody(String body) {
    final trimmed = body.trim();
    return trimmed.length > 140 ? '${trimmed.substring(0, 140)}…' : trimmed;
  }
}
