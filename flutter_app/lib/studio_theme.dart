import 'package:flutter/material.dart';

const studioFontFamily = 'SF Pro Display';
const studioFontFallback = <String>[
  'SF Pro Text',
  'Inter',
  '-apple-system',
  'BlinkMacSystemFont',
  'sans-serif',
];

class StudioPalette {
  const StudioPalette({required this.name, required this.accent, required this.secondary});
  final String name;
  final Color accent;
  final Color secondary;

  static const presets = <StudioPalette>[
    StudioPalette(name: 'Emerald-Mint', accent: Color(0xFF9BFFC4), secondary: Color(0xFF55E6A0)),
    StudioPalette(name: 'Violet-Cyan', accent: Color(0xFFB9A2FF), secondary: Color(0xFF61D9FF)),
    StudioPalette(name: 'Amber-Rose', accent: Color(0xFFFFD28D), secondary: Color(0xFFFF8FAE)),
    StudioPalette(name: 'Silver-Slate', accent: Color(0xFFD9E2E8), secondary: Color(0xFF8EA7B7)),
  ];
}

class StudioTheme {
  static TextStyle textStyle({
    double? fontSize,
    FontWeight? fontWeight,
    Color? color,
    double? height,
    double? letterSpacing,
  }) =>
      TextStyle(
        fontFamily: studioFontFamily,
        fontFamilyFallback: studioFontFallback,
        fontSize: fontSize,
        fontWeight: fontWeight,
        color: color,
        height: height,
        letterSpacing: letterSpacing,
      );

  static ThemeData build(StudioPalette palette) {
    final scheme = ColorScheme.fromSeed(
      seedColor: palette.accent,
      brightness: Brightness.dark,
      surface: const Color(0xFF171717),
    );
    final baseTheme = ThemeData.dark();
    final baseTextTheme = baseTheme.textTheme.apply(
      bodyColor: const Color(0xFFF2F2F2),
      displayColor: const Color(0xFFF2F2F2),
      fontFamily: studioFontFamily,
      fontFamilyFallback: studioFontFallback,
    );

    return ThemeData(
      useMaterial3: true,
      brightness: Brightness.dark,
      fontFamily: studioFontFamily,
      fontFamilyFallback: studioFontFallback,
      scaffoldBackgroundColor: const Color(0xFF121212),
      colorScheme: scheme.copyWith(
        primary: palette.accent,
        secondary: palette.secondary,
        surface: const Color(0xFF171717),
      ),
      cardColor: const Color(0xFF191919),
      dividerColor: const Color(0xFF303030),
      textTheme: baseTextTheme,
      filledButtonTheme: FilledButtonThemeData(
        style: FilledButton.styleFrom(
          backgroundColor: palette.accent,
          foregroundColor: const Color(0xFF07150D),
          padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 14),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
          textStyle: textStyle(fontSize: 12, fontWeight: FontWeight.w600, letterSpacing: -0.1),
        ),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: OutlinedButton.styleFrom(
          foregroundColor: const Color(0xFFF2F2F2),
          side: const BorderSide(color: Color(0xFF303030)),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
          textStyle: textStyle(fontSize: 12, fontWeight: FontWeight.w600, letterSpacing: -0.1),
        ),
      ),
      textButtonTheme: TextButtonThemeData(
        style: TextButton.styleFrom(
          foregroundColor: palette.accent,
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(10),
            side: BorderSide(color: palette.accent.withValues(alpha: 0.35)),
          ),
          backgroundColor: palette.accent.withValues(alpha: 0.08),
          textStyle: textStyle(fontSize: 12, fontWeight: FontWeight.w600),
        ),
      ),
      chipTheme: baseTheme.chipTheme.copyWith(
        backgroundColor: const Color(0xFF1A1A1A),
        selectedColor: palette.accent.withValues(alpha: 0.16),
        side: const BorderSide(color: Color(0xFF303030)),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(9)),
        labelStyle: textStyle(fontSize: 12, fontWeight: FontWeight.w600, color: const Color(0xFFB5B5B5)),
        secondaryLabelStyle: textStyle(fontSize: 12, fontWeight: FontWeight.w600, color: palette.accent),
      ),
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: const Color(0xFF101010),
        hintStyle: textStyle(color: const Color(0xFF737373), fontSize: 12),
        border: OutlineInputBorder(borderRadius: BorderRadius.circular(10), borderSide: const BorderSide(color: Color(0xFF303030))),
        enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(10), borderSide: const BorderSide(color: Color(0xFF303030))),
        focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(10), borderSide: BorderSide(color: palette.accent)),
      ),
    );
  }
}
