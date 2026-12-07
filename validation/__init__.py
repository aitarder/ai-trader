"""validation/ — métricas netas de costes, walk-forward con purga, Sharpe deflactado e informe de validación.

Uso típico (motor S5):

    settings = load_validation_settings()
    windows = walk_forward_windows_for_split(data_config.split, settings.walk_forward)
    result = run_walk_forward(windows, evaluate, periods_per_year)
    report = build_walk_forward_report(result, periods_per_year=..., thresholds=settings.thresholds)
"""
