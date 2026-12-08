"""Regression coverage for the model-first launcher; no engine starts."""
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from os import terminal_size
from pathlib import Path
from unittest.mock import patch
from test_merged_load import tui


class Lightweight(unittest.TestCase):
    def test_model_draft_is_reused_and_cancel_does_not_start(self):
        from test_config_profile import config_item
        with tempfile.TemporaryDirectory() as td, patch.object(tui, 'STATE_DIR', Path(td)), \
                patch.object(tui, 'settings_page') as settings, patch.object(tui, 'start_profile') as start:
            item = config_item()
            tui.config_profile_page(item)
            first = settings.call_args.args[0]
            profile = tui._prof.load(first)
            profile['name'] = 'Remember my model settings'
            tui._prof.save(first, profile)
            tui.config_profile_page(item)
            self.assertEqual(first, settings.call_args.args[0])
            self.assertEqual(tui._prof.load(first)['name'], profile['name'])
            start.assert_not_called()
            tui.config_profile_page(item, launch=True)
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0].profile['name'], profile['name'])

    def test_models_deduplicate_but_profiles_remain(self):
        from test_config_profile import config_item
        first, second = config_item(), config_item()
        profile = tui.Item('profile', 'Saved shortcut', 'READY', Path('shortcut.json'))
        with patch.object(tui, 'installed_configs', return_value=[first, second]), \
                patch.object(tui, 'profile_items', return_value=[profile]), \
                patch.object(tui, 'gguf_items', return_value=([], [])), \
                patch.object(tui, 'ready_pack_items', return_value=[]):
            items, count = tui.all_items(Path('.'), False)
        self.assertEqual(items, [profile, first])

    def test_log_rotation_preserves_previous_log(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / 'tui.log'
            log.write_bytes(b'x' * (2 * 1024 * 1024 + 1))
            with patch.object(tui, 'LOG_FILE', log), patch.object(tui, 'STATE_DIR', Path(td)):
                tui.maintain_files()
            self.assertFalse(log.exists())
            self.assertEqual(log.with_suffix('.log.1').stat().st_size, 2 * 1024 * 1024 + 1)

    def test_settings_start_uses_current_values_without_saving_shortcut(self):
        from test_config_profile import config_item
        with tempfile.TemporaryDirectory() as td:
            draft = Path(td) / 'model.json'
            tui._prof.save(draft, tui.profile_from_config(config_item()))
            original = draft.read_bytes()
            context = next(option for option in tui._set.ITEMS if option.key == 'max_context')
            with patch.object(tui, 'paint'), patch.object(tui, 'read_key', side_effect=['enter', 'l', 'esc']), \
                    patch.object(tui, 'confirm_page', return_value=True), \
                    patch.object(tui._set, 'env_items', return_value=[]), \
                    patch.object(tui._set, 'with_dynamic', return_value=[context]), \
                    patch.object(tui, '_settings_input', return_value='131072'), \
                    patch.object(tui._prof, 'is_protected', return_value=True), \
                    patch.object(tui, 'start_profile') as start:
                result = tui.settings_page(draft)
            self.assertEqual(start.call_count, 1)
            self.assertEqual(context.get(start.call_args.args[0].profile), '131072')
            self.assertEqual(result.profile_path, draft)
            self.assertEqual(draft.read_bytes(), original)

    def test_home_profile_menu_defaults_to_launch_and_l_skips_it(self):
        profile = tui.Item('profile', 'Saved', 'READY', Path('run.json'),
                           profile_path=Path('saved.json'), profile={})
        with patch.object(tui, 'all_items', return_value=([profile], 0)), \
                patch.object(tui, 'read_key', side_effect=[
                    'i', 'enter', 'esc', 'enter', 'down', 'enter', 'enter', 'enter', 'l', 'q']), \
                patch.object(tui, 'maintain_files'), patch.object(tui, 'enable_ansi'), \
                patch.object(tui, 'render_menu'), patch.object(tui, 'full_clear'), patch.object(tui, 'paint'), \
                patch.object(tui, 'LiveStatus'), patch.object(tui, 'settings_page') as settings, \
                patch.object(tui, 'start_profile') as start:
            tui.main()
        settings.assert_called_once_with(profile.profile_path)
        self.assertEqual(start.call_count, 2)
        self.assertTrue(all(call.args == (profile,) for call in start.call_args_list))

    def test_start_log_pins_header_and_can_pause_and_resume(self):
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / 'engine.log'
            log.write_bytes(b'old session\n')
            chunks = iter([
                (b'line 1\nline 2\nline 3\nline 4\nline 5\nline 6\nline 7\nline 8\npart', ''),
                (b'ial\n', 'pgup'),
                (b'ready log\n', ''),
                (b'', 'end'),
                (b'', ''),
                (b'', 'esc'),
            ])

            def next_key(timeout):
                self.assertIsNotNone(timeout)
                data, key = next(chunks)
                with log.open('ab') as handle:
                    handle.write(data)
                return key

            stream = StringIO()
            live = (8080, {}, '97.2 tok/s now  2232 expert slots', [], None)
            updated = (8080, {}, '103.5 tok/s now  2232 expert slots', [], None)
            with redirect_stdout(stream), patch.object(tui.shutil, 'get_terminal_size', return_value=terminal_size((100, 13))), \
                    patch.object(tui, 'paint_log_rows', wraps=tui.paint_log_rows) as paint, \
                    patch.object(tui, 'read_key', side_effect=next_key), patch.object(tui, 'LIVE') as sampler:
                sampler.get.side_effect = [live, live, live, live, updated]
                tui.log_page('LOADING', 'model', 8080, sources=[log], active=iter([True, False]).__next__,
                             finished=lambda: ('RUNNING', 'model', 8080),
                             record_finished=False, scroll=True,
                             header=['Drafter (profile): dflash2', 'Model folder: E:/Model'])

            frames = [call.args[0] for call in paint.call_args_list]
            self.assertEqual(len(frames), 6)
            for rows in frames:
                self.assertEqual(rows[3:5], ['Drafter (profile): dflash2', 'Model folder: E:/Model'])
                self.assertNotIn('old session', rows)
            self.assertIn('LOADING', frames[0][1])
            self.assertIn('RUNNING', frames[1][1])
            self.assertIn(tui.CYAN + live[2], frames[1][2])
            self.assertEqual(frames[2], frames[3], 'new lines must not move a paused view')
            self.assertIn('partial', frames[-1])
            self.assertIn('ready log', frames[-1])
            self.assertIn(tui.CYAN + updated[2], frames[-1][2])
            self.assertEqual(frames[-1][3:], frames[-2][3:])
            output = stream.getvalue()
            self.assertEqual(output.count('\x1b[2J'), 1)
            self.assertEqual(output.count('Drafter (profile): dflash2'), 1)


if __name__ == '__main__':
    unittest.main()
