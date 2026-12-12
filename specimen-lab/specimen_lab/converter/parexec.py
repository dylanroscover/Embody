"""routes the converter's parameter callbacks to its ConverterExt handlers, _on<Par>Pulse and _on<Par>ValueChange"""


def onPulse(par: Par) -> None:
    _dispatch(f'_on{par.name}Pulse', par)


def onValueChange(par: Par, prev: object) -> None:
    _dispatch(f'_on{par.name}ValueChange', par, prev)


def _dispatch(name: str, *args: object) -> None:
    """call the handler when the extension has one; a handler that raises shows as this dat's script error"""
    handler = getattr(parent.Converter.ext.Converter, name, None)
    if handler is not None:
        handler(*args)
