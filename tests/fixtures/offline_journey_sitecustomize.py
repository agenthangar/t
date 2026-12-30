"""Replace hardware discovery with two synthetic, verified model leases."""
import runpy

original = runpy.run_path


def fixture(path, *args, **kwargs):
    result = original(path, *args, **kwargs)
    if str(path).endswith('/t_local_inference.py'):
        namespace = result['lead'].__globals__
        rows = [dict(model=name, provider='lmstudio', ready=True, fit=True,
                     input_modalities=['text', 'image'] if name == 'fixture-image' else ['text'])
                for name in ('fixture-text', 'fixture-image')]
        namespace['catalogue'] = lambda **kw: {'models': rows}
        namespace['leased_runtime'] = lambda chosen: dict(
            base='http://127.0.0.1:9', alias=chosen['model'])
        result.update(catalogue=namespace['catalogue'], leased_runtime=namespace['leased_runtime'])
    return result


runpy.run_path = fixture
