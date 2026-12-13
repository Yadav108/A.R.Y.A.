from arya.tools.registry._args import text


async def get_weather(args: dict) -> str:
    from arya.tools.weather import geocode, get_weather as fetch

    city = text(args, "city", "weather")
    try:
        latitude = float(args["latitude"])
        longitude = float(args["longitude"])
    except (KeyError, TypeError, ValueError):
        # Small local models don't know coordinates — look the city up.
        latitude, longitude, city = await geocode(city)
    return await fetch(city=city, latitude=latitude, longitude=longitude)


TOOL = {
    "name": "get_weather",
    "description": "Get current weather for a city",
    "parameters": {
        "type": "object",
        "properties": {
            "city": {
                "type": "string",
                "description": "The city name to fetch weather for",
            },
            "latitude": {
                "type": "number",
                "description": "Latitude of the city (optional — looked up from the name if omitted)",
            },
            "longitude": {
                "type": "number",
                "description": "Longitude of the city (optional — looked up from the name if omitted)",
            },
        },
        "required": ["city"],
    },
    "handler": get_weather,
    "danger": "safe",
}
