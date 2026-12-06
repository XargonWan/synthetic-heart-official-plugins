# Weather

Puts the weather of the place the synth lives in into every prompt, so it can mention it or act on
it without being asked. Optionally asks the synth to send the trainer a weather update every day.

The place and the time zone are the ones SyntH knows for the synth (its location setting); the data
comes from [wttr.in](https://wttr.in). The last good reading is kept: when the service is down the
synth keeps the previous one rather than being told the weather is unavailable. With no place set
there is nothing to look up and no weather is shown.

## Settings

| Setting | Meaning |
|---------|---------|
| Weather Fetch Interval | Minutes between fetches (default 60). |
| Daily Weather Report | Turn the daily update on. |
| Daily Weather Report Time | Local time of the update, `HH:MM` (default 06:00). It is still sent up to two hours late (after a restart), never later. |
| Daily Weather Report Language | The language to write it in. Empty: the synth's own. |
| Daily Weather Report Chat | Where it goes: a chat path such as `telegram_bot/12345`, or an interface id for its trainer. The extension can reach only the chat written here. |

## Action

`trigger_weather_report`: asks the synth to send the weather update now, to the chat above.

## Next to Home Assistant

If the Home Assistant extension also supplies the weather (from the house's own sensors), the
synth sees both under their own headings. Turn the one you do not want off from Plugins.
