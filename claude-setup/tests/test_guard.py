import importlib.util, json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location('guard', os.path.join(ROOT, 'hooks', 'checkpoint_guard.py'))
g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g)

def transcript(tmp, ctx):
    p = os.path.join(tmp, 't.jsonl')
    with open(p, 'w') as f:
        f.write(json.dumps({'type': 'assistant', 'message': {'usage': {
            'input_tokens': 10, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': ctx}}}) + '\n')
    return p

tmp = tempfile.mkdtemp()
t = transcript(tmp, 50000)
assert g.evaluate('s', t, {})[0] == ''
t = transcript(tmp, 320000)
txt, st = g.evaluate('s', t, {})
assert '32 万' in txt and st['prompts'] == 0 and st['armed_at'] == 620010
assert g.evaluate('s', t, {'s': st})[0] == ''
assert g.evaluate('missing', '/no/such/file', {})[0] == ''
print('guard tests ok')
