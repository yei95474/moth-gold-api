"""Isolated data for the SaBai Android guest-search acceptance test."""

import os
from pathlib import Path
import sys
import time


OFFER = {
    "uuid": "ac6e8ca4-591b-4aa3-8db7-98e69fd73017",
    "title": "Bamboo basket",
    "description": "A handwoven basket from a test fixture.",
    "owner_uuid": "b2267780-d0e9-4bf8-a38a-2cb86f516fa8",
    "pilot_area_uuid": "5ca1b932-8f33-40a9-b21a-011440544321",
}


class GuestOffersFixture:
    def select(self, table, params):
        if table == "setting":
            return []
        if table == "offer":
            title_filter = dict(params).get("title")
            keyword = (title_filter or "").removeprefix("ilike.*").removesuffix("*").lower()
            if keyword == "qc-slow":
                time.sleep(2.5)
            elif keyword not in OFFER["title"].lower():
                return []
            return [OFFER]
        if table == "account":
            return [{"uuid": OFFER["owner_uuid"], "account_status": "active", "display_name": "Fixture Maker"}]
        if table == "pilot_area":
            return [{"uuid": OFFER["pilot_area_uuid"], "name": "Fixture Pilot", "is_active": True}]
        raise AssertionError(f"Unexpected fixture table: {table}")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    os.environ["CODE_NAME_WEB_PROXY_KEY"] = "lt8-fixture-web"
    os.environ["CODE_NAME_API_PROXY_KEY"] = "lt8-fixture-api"

    from app import create_app

    from flask import request

    from moth_gold.responses import response

    application = create_app(database_factory=GuestOffersFixture)

    @application.after_request
    def quality_control_responses(result):
        if request.path != "/api/offers" or result.status_code != 200:
            return result
        query = request.args.get("q")
        if query == "qc-malformed":
            result.set_data('{"data":{"items":{}},"feedback":{"opCode":"MG-000"}}')
        if query == "qc-unauthorized":
            result = application.make_response(response(None, "UNAUTHORIZED", "Fixture rejection.", 401))
            result.headers["X-Code-Name-Api-Proxy-Key"] = os.environ["CODE_NAME_API_PROXY_KEY"]
        return result

    application.run(host="127.0.0.1", port=19780)
