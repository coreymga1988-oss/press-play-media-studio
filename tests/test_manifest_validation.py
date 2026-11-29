"""Regression checks for per-track HLS/DASH subtitle manifest metadata."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "scripts" / "PressPlayAnime-Encoder.ps1").read_text(encoding="utf-8-sig")


def get_attr(line: str, name: str) -> str:
    match = re.search(rf"(?:^|,)\s*{re.escape(name)}=(?:\"((?:[^\"]|\"\")*)\"|([^,]*))", line, re.I)
    if not match:
        return ""
    return match.group(1).replace('""', '"') if match.group(1) is not None else match.group(2).strip()


def set_quoted_attr(line: str, name: str, value: str) -> str:
    replacement = f'{name}="{value.replace(chr(34), "")}"'
    pattern = rf'(?i)(?<=,)\s*{re.escape(name)}=(?:"(?:[^"]|"")*"|[^,]*)'
    if re.search(pattern, line):
        return re.sub(pattern, lambda _: replacement, line, count=1)
    return line + "," + replacement


class ManifestValidationTests(unittest.TestCase):
    def test_hls_default_text_group_is_normalized_and_variant_linked(self):
        # Shaka may emit its built-in default text group when a version does not
        # retain the requested custom group ID for text descriptors.
        line = ('#EXT-X-MEDIA:TYPE=SUBTITLES,URI="text/track_01_english/main.m3u8",'
                'GROUP-ID="default-text-group",LANGUAGE="eng",NAME="English",DEFAULT=NO')
        normalized = set_quoted_attr(line, "GROUP-ID", "subtitles")
        normalized = set_quoted_attr(normalized, "LANGUAGE", "eng")
        normalized = set_quoted_attr(normalized, "NAME", "English")
        variant = '#EXT-X-STREAM-INF:BANDWIDTH=1000000,SUBTITLES="default-text-group"'
        variant = set_quoted_attr(variant, "SUBTITLES", "subtitles")
        self.assertEqual(get_attr(normalized, "URI"), "text/track_01_english/main.m3u8")
        self.assertEqual(get_attr(normalized, "GROUP-ID"), "subtitles")
        self.assertEqual(get_attr(normalized, "LANGUAGE"), "eng")
        self.assertEqual(get_attr(normalized, "NAME"), "English")
        self.assertEqual(get_attr(variant, "SUBTITLES"), get_attr(normalized, "GROUP-ID"))

    def test_hls_normalization_is_bound_to_each_known_track_uri(self):
        self.assertIn("$lineUri.EndsWith($expectedUri", SCRIPT)
        self.assertIn("$foundHlsSubtitleUris.Contains($expectedUri)", SCRIPT)
        self.assertIn("Shaka master playlist has no subtitle rendition URI", SCRIPT)
        self.assertIn("Set-HlsQuotedAttributeValue -Line $updated -Name 'GROUP-ID' -Value 'subtitles'", SCRIPT)
        self.assertIn("Set-HlsQuotedAttributeValue -Line $updated -Name 'LANGUAGE'", SCRIPT)
        self.assertIn("Set-HlsQuotedAttributeValue -Line $updated -Name 'NAME'", SCRIPT)

    def test_hls_validation_checks_real_attributes_and_variant_group_reference(self):
        self.assertIn("Get-HlsAttributeValue -Line $hlsMediaLine -Name 'LANGUAGE'", SCRIPT)
        self.assertIn("Get-HlsAttributeValue -Line $hlsMediaLine -Name 'NAME'", SCRIPT)
        self.assertIn("Get-HlsAttributeValue -Line $hlsMediaLine -Name 'GROUP-ID'", SCRIPT)
        self.assertIn("Get-HlsAttributeValue -Line $variantLine -Name 'SUBTITLES'", SCRIPT)
        self.assertIn("HLS subtitle metadata mismatch", SCRIPT)
        self.assertNotIn("$masterText -notmatch '(?im)^#EXT-X-STREAM-INF:[^\\r\\n]*SUBTITLES=\"subtitles\"'", SCRIPT)

    def test_dash_metadata_is_normalized_and_then_validated_per_segment_template(self):
        self.assertIn("Find-DashAdaptationSetByTemplate -Document $dashXml -ContentType 'text'", SCRIPT)
        self.assertIn("$AdaptationSet.SetAttribute('lang',$Language)", SCRIPT)
        self.assertIn("Set-DashAdaptationMetadata -Document $dashXml -AdaptationSet $matchingSet -Language ([string]$s.Language) -DisplayName $safeTextName -Role 'subtitle'", SCRIPT)
        self.assertIn("$labelNode.InnerText = $DisplayName", SCRIPT)
        self.assertIn("$roleNode.SetAttribute('value',$Role)", SCRIPT)
        self.assertIn("DASH subtitle label does not match the selected track name", SCRIPT)
        self.assertIn("Normalize-DashTemplatePath", SCRIPT)
        self.assertIn("IndexOf($expectedToken,[System.StringComparison]::OrdinalIgnoreCase)", SCRIPT)
        self.assertIn("Set-DashAdaptationMetadata -Document $dashXml -AdaptationSet $matchingSet -Language ([string]$a.Language) -DisplayName $safeAudioName -Role $audioRole", SCRIPT)
        self.assertIn("DASH subtitle language does not match the selected language", SCRIPT)
        self.assertIn("WebVTT-in-MP4 (wvtt)", SCRIPT)
        self.assertIn("DASH subtitle initialization segment is missing", SCRIPT)
        self.assertIn("has no fragmented-MP4 WebVTT media segments", SCRIPT)

    def test_hls_and_dash_paths_are_normalized_before_track_matching(self):
        self.assertIn("Normalize-HlsUriPath (Get-HlsAttributeValue -Line $line -Name 'URI')", SCRIPT)
        self.assertIn("function Normalize-DashTemplatePath", SCRIPT)
        self.assertIn("[System.Uri]::UnescapeDataString($value)", SCRIPT)
        self.assertIn("IndexOf($expectedToken,[System.StringComparison]::OrdinalIgnoreCase)", SCRIPT)

    def test_hls_audio_and_subtitle_groups_are_linked_to_all_variants(self):
        self.assertIn("-Name 'AUDIO' -Value 'audio'", SCRIPT)
        self.assertIn("-Name 'SUBTITLES' -Value 'subtitles'", SCRIPT)
        self.assertIn("HLS video variant does not reference the audio group", SCRIPT)
        self.assertIn("HLS video variant does not reference subtitle group", SCRIPT)

    def test_dash_audio_and_text_tracks_are_normalized_and_validated_independently(self):
        self.assertIn("-ContentType 'audio' -PathToken (\"audio/{0}/\" -f $audioSlug)", SCRIPT)
        self.assertIn("-ContentType 'text' -PathToken (\"text/{0}/\" -f $textSlug)", SCRIPT)
        self.assertIn("DASH audio label does not match selected track name", SCRIPT)
        self.assertIn("DASH subtitle label does not match the selected track name", SCRIPT)
        self.assertIn("DASH audio initialization segment is missing", SCRIPT)
        self.assertIn("DASH subtitle initialization segment is missing", SCRIPT)
        self.assertIn("DASH audio '{0}' has no fragmented MP4 media segments", SCRIPT)
        self.assertIn("DASH subtitle '{0}' has no fragmented-MP4 WebVTT media segments", SCRIPT)

    def test_manifest_validation_is_not_replaced_by_count_only_checks(self):
        self.assertIn("HLS subtitle segment is missing", SCRIPT)
        self.assertIn("HLS subtitle segment is not valid WebVTT", SCRIPT)
        self.assertIn("HLS subtitle playlist for '{0}' is not a complete VOD playlist", SCRIPT)
        self.assertIn("DASH subtitle '{0}' has no SegmentTemplate", SCRIPT)


if __name__ == "__main__":
    unittest.main()
