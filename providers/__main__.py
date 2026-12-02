"""Run the Search Lab from a terminal without a database."""

import argparse
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .contracts import SearchCriteria
from .imports import import_listings
from .search import build_search_query


def main() -> int:
    parser = argparse.ArgumentParser(description="TripForge Search Lab v0.2")
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import", help="Проверить и нормализовать файл CSV или JSON")
    importer.add_argument("file", type=Path)
    importer.add_argument("--demo", action="store_true", help="Пометить записи как демонстрационные")
    query = commands.add_parser("query", help="Сформировать запрос для ручного поиска")
    query.add_argument("city")
    query.add_argument("check_in", type=date.fromisoformat)
    query.add_argument("check_out", type=date.fromisoformat)
    query.add_argument("guests", type=int)
    args = parser.parse_args()
    try:
        if args.command == "import":
            result = import_listings(args.file, demo=args.demo)
            output = asdict(result)
            exit_code = 0 if result.complete else 1
        else:
            prompt, url = build_search_query(SearchCriteria(args.city, args.check_in, args.check_out, args.guests))
            output = {"query": prompt, "url": url, "ai_mode_url": "https://www.google.com/ai"}
            exit_code = 0
    except OSError:
        parser.error("Не удалось прочитать файл.")
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(output, ensure_ascii=False, default=str, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
