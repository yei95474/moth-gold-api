from flask import jsonify

from .codes import OP_CODES


def response(data, code, message, status=200):
    return jsonify(
        {
            "data": data,
            "feedback": {
                "opCode": OP_CODES[code],
                "message": message,
            },
        }
    ), status
