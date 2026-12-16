import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:alphacut_ai_studio/main.dart';

void main() {
  testWidgets('renders the three workspaces and starts in standalone mode', (tester) async {
    tester.view.physicalSize = const Size(1280, 900);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(const AlphaCutApp());
    await tester.pumpAndSettle();
    expect(find.text('Alphacut AI Studio.'), findsOneWidget);
    expect(find.textContaining('NVIDIA Local GPU · Bolt-E4B & Nano-VL-8B'), findsOneWidget);
    expect(find.text('png · jpg · webp · video'), findsOneWidget);
    expect(find.text('Follow @maisaifulhoon  ↗'), findsOneWidget);
    expect(find.text('Image Background Remove'), findsOneWidget);
    expect(find.text('Video'), findsWidgets);
    expect(find.text('AI Mode'), findsOneWidget);
    expect(find.text('Insert to Timeline'), findsNothing);
    expect(find.text('V1'), findsNothing);
    expect(find.byIcon(Icons.extension_outlined), findsOneWidget); // only inside hero banner, not in topBar (tooltip absent)
    expect(find.byTooltip('Connected NLE plugin'), findsNothing);

    expect(find.text('ALPHACUT AI STUDIO · 0.3.0 beta'), findsOneWidget);
    expect(find.textContaining('Inline (Kaggle)'), findsNothing);

    // Image workspace renders a compact single model selector pill instead of multi-row strips.
    expect(find.text('No models ready'), findsOneWidget);
    expect(find.text('Groq · Default'), findsNothing);
    expect(find.text('NVIDIA Online Slot 3 (.env)'), findsNothing);

    await tester.tap(find.text('No models ready'));
    await tester.pumpAndSettle();
    expect(find.text('AVAILABLE MODELS'), findsOneWidget);
    expect(find.text('0 READY'), findsOneWidget);
    expect(find.byTooltip('Sync Models'), findsOneWidget);
    expect(find.text('Add an API key or install a local model to unlock models'), findsOneWidget);
    await tester.tap(find.byTooltip('Close'));
    await tester.pumpAndSettle();

    // Video workspace shows the same single compact model trigger.
    await tester.tap(find.text('Video').first);
    await tester.pumpAndSettle();
    expect(find.text('No models ready'), findsOneWidget);

    // AI Mode shows the single compact model button without legacy chip rows.
    await tester.tap(find.text('AI Mode'));
    await tester.pumpAndSettle();
    expect(find.text('Direct the next frame'), findsOneWidget);
    expect(find.text('No models ready'), findsOneWidget);
    expect(find.text('GENERATION MODELS'), findsNothing);
    expect(find.text('0 / 2'), findsNothing);

    await tester.tap(find.byIcon(Icons.more_vert));
    await tester.pumpAndSettle();
    expect(find.text('Plugins & Offline Models'), findsOneWidget);
    expect(find.text('Plugins'), findsOneWidget);
    expect(find.text('OFFLINE NVIDIA MODELS'), findsOneWidget);
    expect(find.text('0 / 2'), findsOneWidget);
    expect(find.text('Locate'), findsNWidgets(2));
    expect(find.text('Download'), findsNWidgets(2));
    expect(find.descendant(of: find.byType(Dialog), matching: find.byIcon(Icons.download_outlined)), findsNWidgets(2));

    // Clicking Download opens the hardware capability confirmation popup instead of downloading blindly.
    await tester.tap(find.text('Download').first);
    await tester.pumpAndSettle();
    expect(find.text('HARDWARE CAPABILITY CHECK'), findsOneWidget);
    expect(find.text('YOUR SYSTEM HARDWARE'), findsOneWidget);
    expect(find.text('MODEL REQUIREMENT'), findsOneWidget);
    expect(find.text('Confirm & Download'), findsOneWidget);
    expect(find.text('Cancel'), findsOneWidget);

    await tester.tap(find.text('Cancel'));
    await tester.pumpAndSettle();
  });
}
