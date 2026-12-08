"""No GPU, downloads or user-setting writes: installed official-family regression tests."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import manager_config
ROOT = manager_config.strata_root()
SOURCE = manager_config.source_dir(ROOT)
sys.path.insert(0, str(SOURCE))
from tools.gguf_reader import GGUFFile as OfficialGGUFFile
spec = importlib.util.spec_from_file_location('manager_official_setup_test', SOURCE / 'setup.py')
assert spec is not None and spec.loader is not None
official = importlib.util.module_from_spec(spec)
spec.loader.exec_module(official)
sys.modules.setdefault('setup', official)
spec = importlib.util.spec_from_file_location('manager_family_tui_test', HERE / 'STRATA-TUI.py')
assert spec is not None and spec.loader is not None
tui = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tui
spec.loader.exec_module(tui)


class OfficialFamilies(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        for name, value in [('strata_setup', official), ('GGUFFile', OfficialGGUFFile),
                            ('SETTINGS_FILE', self.tmp / 'settings.json'),
                            ('RUNTIME_FILE', self.tmp / 'runtime.json'), ('LOG_FILE', self.tmp / 'tui.log')]:
            p = patch.object(tui, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_retired_deepseek_config_is_unsupported_without_touching_files(self):
        import json
        from strata_control import retired
        path = self.tmp / 'strata-deepseek-v4.1-flash-ist-das-1.75bpw.json'
        original = json.dumps({'model_name': 'deepseek-v4.1-flash', 'arch': 'deepseek41',
                               'exe': 'missing-strata-dsv41.exe',
                               'args': ['--pack', str(self.tmp / 'missing-pack')]})
        path.write_text(original)
        with patch.object(tui, 'config_identity') as identity, \
                patch.object(tui, 'config_ready') as readiness:
            items = tui.installed_configs(self.tmp)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.status, 'UNSUPPORTED')
        self.assertIn('no longer supported', item.reason)
        self.assertEqual(item.title, 'deepseek-v4.1-flash')
        identity.assert_not_called()
        readiness.assert_not_called()
        self.assertEqual(path.read_text(), original)
        self.assertEqual(list(self.tmp.iterdir()), [path])
        # Current public families must still follow the normal readiness path.
        with patch.object(retired, 'config_file_reason', return_value=None), \
                patch.object(tui, 'config_identity', return_value=('qwen', 'IQ3_S', None, 8192)), \
                patch.object(tui, 'config_ready', return_value=(True, [])) as readiness:
            self.assertEqual(tui.installed_configs(self.tmp)[0].status, 'READY')
        readiness.assert_called_once()

    def write_gguf(self, path, arch, index=0, count=1, expert_type=29, integer_metadata=False):
        import struct
        def string(s):
            b = s.encode()
            return struct.pack('<Q', len(b)) + b
        md = {'general.architecture': arch, 'split.no': index, 'split.count': count,
              arch + '.expert_count': 384, arch + '.expert_used_count': 6}
        if arch == 'qwen4exp':
            md.update(tui.ARCH_REQUIRED)
        header = b'GGUF' + struct.pack('<IQQ', 3, 2 if integer_metadata else 1, len(md))
        for key, value in md.items():
            header += string(key)
            header += struct.pack('<I', 8) + string(value) if isinstance(value, str) else struct.pack('<II', 4, value)
        header += string('blk.0.ffn_gate_exps.weight') + struct.pack('<IQIQ', 1, 256, expert_type, 0)
        from tools.gguf_reader import BLOCK_GEOMETRY, GGML_TYPES
        payload = 256 // BLOCK_GEOMETRY[GGML_TYPES[expert_type]][0] * BLOCK_GEOMETRY[GGML_TYPES[expert_type]][1]
        if integer_metadata:
            offset = (payload + 31) // 32 * 32
            header += string('engram_token_map.weight') + struct.pack('<IQIQ', 1, 8, 26, offset)
            payload = offset + 32
        path.write_bytes(header + b'\0' * ((-len(header)) % 32 + payload))

    pass

    pass

    pass

    def test_qwen_component_reference_uses_official_resolution_without_changing_config(self):
        import copy
        from strata_control import engine_component as ec
        pack = self.tmp / 'component-pack'
        tokenizer = pack / 'tokenizer'
        tokenizer.mkdir(parents=True)
        (pack / 'native_experts.txt').write_text('fixture')
        for name in ('vocab.json', 'merges.txt', 'token_type.json'):
            (tokenizer / name).write_text('{}')
        exe = self.tmp / 'strata.exe'
        exe.write_bytes(b'fixture - never executed')
        cfg = {'exe': 'component:strata-engine', 'args': ['--pack', str(pack)],
               'tokenizer': str(tokenizer)}
        original = copy.deepcopy(cfg)
        with patch.object(ec, 'expand', return_value=str(exe)) as resolve:
            ready, problems = tui.config_ready(cfg)
        self.assertTrue(ready, problems)
        resolve.assert_called_once_with('component:strata-engine', cfg, full=False)
        self.assertEqual(cfg, original)
        tui._ENGINE_CHECKS.clear()           # the menu keeps a result while the component folder is unchanged
        with patch.object(ec, 'expand', side_effect=ec.EngineMissing('missing component', self.tmp)):
            ready, problems = tui.config_ready(cfg)
        self.assertFalse(ready)
        self.assertTrue(any('missing component' in p for p in problems), problems)

    pass

    pass

    def test_ready_pack_family_is_discovered_without_a_base_gguf(self):
        model = next(m for m, d in official.MODELS.items() if 'nvfp4' in d.get('families', ()))
        files = official.ready_needed(model, self.tmp)
        first = official.ready_where(self.tmp, files[0])
        first.parent.mkdir(parents=True)
        first.write_bytes(b'partial local pack')
        items, _ = tui.all_items(self.tmp, False, self.tmp)
        packs = [i for i in items if i.family == 'nvfp4']
        self.assertEqual(len(packs), 1)
        self.assertEqual((packs[0].model, packs[0].status), (model, 'PREPARE'))
        self.assertIn('missing', packs[0].reason.lower())
        cmd = tui.prepare_command(packs[0])
        self.assertNotIn('--gguf-dir', cmd)
        self.assertEqual(cmd[cmd.index('--models-dir') + 1], str(self.tmp))
        self.assertEqual(cmd[cmd.index('--family') + 1], 'nvfp4')

    pass

    def test_published_unsloth_shard_overrides_do_not_create_a_fake_variant(self):
        model = 'UD-IQ4_XS'
        family = 'unsloth'
        name = official.model_file(official.FAMILIES[family], model, 1)
        self.assertIsNone(tui.variant_hint(self.tmp, self.tmp / name, family, model))

    def test_ready_pack_config_repair_reuses_models_root_not_dense_gguf_folder(self):
        import json
        family, model = 'nvfp4', 'NVFP4'
        repo = self.tmp / official.MODELS[model]['repo'].replace('/', '--')
        pack = repo / 'pack'
        pack.mkdir(parents=True)
        cfg = {'exe': str(self.tmp / 'missing-strata.exe'), 'tokenizer': str(pack / 'tokenizer'),
               'args': ['--pack', str(pack), '--native', str(repo / 'dense.gguf')], 'model_name': 'mine'}
        path = self.tmp / 'strata-nvfp4-nvfp4.json'
        path.write_text(json.dumps(cfg))
        item = tui.installed_configs(self.tmp)[0]
        self.assertEqual(item.status, 'PREPARE', item.reason)
        cmd = tui.prepare_command(item)
        self.assertEqual(cmd[cmd.index('--models-dir') + 1], str(self.tmp))
        self.assertNotIn('--gguf-dir', cmd)

    pass

    def test_menu_distinguishes_packs_auxiliaries_and_shows_backend_titles(self):
        items = [tui.Item('pack', 'NVFP4', 'PREPARE', self.tmp),
                 tui.Item('auxiliary', 'Engram', 'AUXILIARY', self.tmp)]
        with patch.object(tui, 'running_status', return_value=None), patch.object(tui, 'paint') as draw:
            tui.render_menu(items, 0, self.tmp, 1, False, '')
        self.assertIn('MODEL', draw.call_args.args[0])
        self.assertIn('AUX', draw.call_args.args[0])
        self.assertIn('non-launchable', draw.call_args.args[0])

    def test_stop_never_signals_a_managed_server_from_a_stale_pid_record(self):
        record = {'pid': 15000, 'port': 8080, 'model_name': 'deepseek-v4.1-flash',
                  'config': str(self.tmp / 'strata-ds.json')}
        with patch.object(tui, 'runtime_load', return_value=record), \
             patch.object(tui, 'health', return_value={'model': 'deepseek-v4.1-flash'}), \
             patch.object(tui, 'append_log') as log, \
             patch.object(tui.time, 'sleep'), patch.object(tui.subprocess, 'run') as kill:
            tui.stop_owned()
        kill.assert_not_called()
        self.assertTrue(any('left the foreign strata' in str(c).lower() for c in log.call_args_list))

    def test_start_records_official_process_identity_for_safe_later_stop(self):
        from strata_control import procs
        item = tui.Item('config', 'Test', 'READY', self.tmp / 'strata-test.json',
                        cfg={'model_name': 'test'}, family='qwen', model='IQ3_S')
        ident = procs.Ident(54321, 'w:fixture', ('python', 'serve/server.py', '--config', str(item.path)))
        with patch.object(tui, 'health', return_value=None), patch.object(tui, 'port_open', return_value=False), \
             patch.object(procs, 'identify', return_value=ident), patch.object(tui.subprocess, 'Popen') as spawn:
            spawn.return_value.pid = 54321
            tui.start_item(item)
        rt = tui.runtime_load()
        self.assertEqual(rt.get('process_token'), ident.token)
        self.assertEqual(rt.get('process_cmd'), list(ident.cmd))
        with patch.object(procs, 'is_same', return_value=False), patch.object(tui.subprocess, 'run') as signal, \
             patch.object(tui, 'health', return_value=None):    # the foreign-stop prompt text probes the port
            tui.stop_owned()
        signal.assert_not_called()

    def test_requested_model_is_not_reported_running_when_port_has_another_model(self):
        item = tui.Item('config', 'Qwen', 'READY', self.tmp / 'strata-test.json',
                        cfg={'model_name': 'qwen-test'}, family='qwen', model='IQ3_S')
        runner = tui.LoadRunner(item)
        runner.serve = False
        with patch.object(tui, 'health', return_value={'model': 'deepseek-v4.1-flash'}):
            result = runner.finish()
        self.assertEqual(result[0], 'ERROR')
        self.assertIn('deepseek-v4.1-flash', result[1])
        self.assertIn('not started', result[1])

    pass

    pass

    def test_catalog_combinations_use_the_official_identity_and_prepare_route(self):
        import json
        checked = []
        for family, definition in tui.official_families().items():
            for model in tui.official_models(family):
                with self.subTest(family=family, model=model):
                    path = self.tmp / ('strata-' + definition.get('tag', '') + model.lower() + '.json')
                    path.write_text(json.dumps({'args': ['--max-context', '8192']}))
                    got_family, got_model, variant, context = tui.config_identity(path)
                    self.assertEqual((got_family, got_model, variant, context), (family, model, None, 8192))
                    item = tui.Item('pack' if definition.get('ready') else 'gguf', model, 'PREPARE', self.tmp,
                                    family=family, model=model)
                    cmd = tui.prepare_command(item)
                    self.assertEqual(cmd[cmd.index('--family') + 1], family)
                    self.assertEqual(cmd[cmd.index('--model') + 1], model)
                    self.assertIn('--no-start', cmd)
                    self.assertEqual('--gguf-dir' in cmd, not definition.get('ready', False))
                    sentinel = object()
                    with patch.object(tui, '_spawn_setup', return_value=sentinel) as spawn:
                        self.assertIs(tui.prepare(item), sentinel)
                    self.assertEqual(spawn.call_args.args[0], cmd)
                    checked.append((family, model))
        self.assertEqual(len(checked), sum(len(tui.official_models(f)) for f in tui.official_families()))

    def test_own_path_and_gyro_are_header_discovered_and_wrong_architecture_is_refused(self):
        import copy
        own = copy.deepcopy(official.OWN_PATH_FAMILIES)
        definition = own['qwen36']
        model = 'Q8_0'
        name = definition['file'].format(q=model)
        self.write_gguf(self.tmp / name, definition['arch'], expert_type=8)
        definition['sha256'][name] = ((self.tmp / name).stat().st_size, 'fixture')
        with patch.object(official, 'OWN_PATH_FAMILIES', own):
            good, _ = tui.gguf_items(self.tmp, set())
            self.assertEqual([(i.family, i.model) for i in good], [('qwen36', 'Q8_0')])
            self.write_gguf(self.tmp / name, 'llama', expert_type=8)
            definition['sha256'][name] = ((self.tmp / name).stat().st_size, 'fixture')
            good, bad = tui.gguf_items(self.tmp, set())
            self.assertFalse(good)
            self.assertTrue(any('Architecture' in i.reason for i in bad))
        # Gyro is named by the official table, not GGUF_QUANT's IQ/Q regex.
        gyro = self.tmp / official.model_file(official.FAMILIES['gyro'], 'Gyro-S', 1)
        self.write_gguf(gyro, 'qwen4exp', expert_type=144)
        self.assertEqual(tui.official_file_identity(gyro), ('gyro', 'Gyro-S'))
        good, _ = tui.gguf_items(self.tmp, set())
        self.assertEqual([(i.family, i.model, i.variant) for i in good], [('gyro', 'Gyro-S', None)])

    pass

    pass

    pass

    def test_new_official_family_entries_are_discovered_without_a_tui_whitelist_edit(self):
        import copy
        own = copy.deepcopy(official.OWN_PATH_FAMILIES)
        definition = copy.deepcopy(own['qwen36'])
        definition.update(title='Future official model', tag='future-', file='Future-official-{q}.gguf')
        definition['models'] = {'Q8_0': {}}
        name = definition['file'].format(q='Q8_0')
        self.write_gguf(self.tmp / name, definition['arch'], expert_type=8)
        definition['sha256'] = {name: ((self.tmp / name).stat().st_size, 'fixture')}
        own['future'] = definition
        with patch.object(official, 'OWN_PATH_FAMILIES', own):
            good, _ = tui.gguf_items(self.tmp, set())
            self.assertEqual([(i.family, i.model) for i in good], [('future', 'Q8_0')])
            command = tui.prepare_command(good[0])
            self.assertEqual(command[command.index('--family') + 1], 'future')
            self.assertNotIn('--vision', command)
            self.assertNotIn('--context', command)

    def test_owned_stop_rechecks_identity_before_a_force_signal(self):
        from strata_control import procs
        record = {'pid': 54321, 'port': 8080, 'model_name': 'test',
                  'process_token': 'w:fixture', 'process_cmd': ['python', 'test-server.py']}
        with patch.object(tui, 'runtime_load', return_value=record), \
             patch.object(procs, 'is_same', side_effect=[True, False]), \
             patch.object(tui, 'health', return_value={'model': 'test'}), \
             patch.object(tui, 'append_log'), patch.object(tui.time, 'sleep'), \
             patch.object(tui.os, 'killpg', create=True) as group_signal, \
             patch.object(tui.subprocess, 'run') as signal:
            tui.stop_owned()
        self.assertEqual(signal.call_count + group_signal.call_count, 1,
                         'PID identity changed after the graceful signal')

    pass


if __name__ == '__main__':
    unittest.main()
