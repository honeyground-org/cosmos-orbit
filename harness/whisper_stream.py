"""Run inside Orbit's mlx-whisper environment; reuse its model for this conversation."""
import contextlib
import json
import sys


def main():
    import mlx_whisper
    from mlx_whisper.transcribe import ModelHolder
    import mlx.core as mx

    model, language = sys.argv[1:]
    with contextlib.redirect_stdout(sys.stderr):
        ModelHolder.get_model(model, mx.float16)
    for line in sys.stdin:
        with contextlib.redirect_stdout(sys.stderr):
            result = mlx_whisper.transcribe(json.loads(line), path_or_hf_repo=model,
                                            language=language, word_timestamps=True, verbose=None)
        print(json.dumps(result, default=float), flush=True)


if __name__ == '__main__':
    main()
