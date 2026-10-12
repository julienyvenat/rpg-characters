import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(prog='rpg-characters')
    sub = parser.add_subparsers(dest='command', required=True)
    serve = sub.add_parser('serve')
    serve.add_argument('--host', default='127.0.0.1')
    serve.add_argument('--port', type=int, default=8002)
    sub.add_parser('mcp', help='servir les outils MCP en stdio (RPG_TOKEN_FILE privé)')
    args = parser.parse_args(argv)
    if args.command == 'mcp':
        from rpg_characters.api.app import create_app
        from rpg_characters.mcp.server import create_mcp
        app = create_app()
        try:
            create_mcp(app, transport='stdio').run(transport='stdio')
        finally:
            app.state.rules.close()
            app.state.characters.engine.dispose()
        return 0
    import uvicorn
    from rpg_characters.api.app import create_app
    from rpg_characters.core.observability import LOG_CONFIG
    uvicorn.run(create_app(), host=args.host, port=args.port, log_config=LOG_CONFIG, access_log=False)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
