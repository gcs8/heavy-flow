# Try Heavy Flow

From the matching release source folder, run `docker compose -f demo.yaml up` and open [127.0.0.1:8088](http://127.0.0.1:8088) after about a minute.
No account or collector is needed. The switch counts traffic and the router watches internet traffic.
In **Mix**, find the gap five days ago. In **Year**, compare the office on weekdays and weekends.
In **Host**, try `camera-1`. Where did it send so much at night? In **Explore**, put `camera-1` on side A and group the last week by client port.
Each start makes a snapshot with a year of hourly totals and eight days of raw flows. Restart to bring it up to date.
The demo has its own network and memory-backed volumes. Setup and Admin are pictures from a [managed install](install.md).
Remove it with `docker compose -f demo.yaml down -v`. Docker keeps the shared Heavy Flow and ClickHouse images.
To remake the pictures, leave the demo running, set up [Python](api.md#development) and [Chromium](ui.md#tests), then run `CLICKHOUSE=/path/to/clickhouse .venv/bin/python -m pytest tests_ui/pictures.py`.
