# Kindle Solar Dashboard

Repurpose an old kindle to keep an eye on electricity consumption, power generation and battery levels. 

Due to rising energy prices in the UK I've created a small Python script on your home server reads your inverter's data from InfluxDB (collected locally by [Grott](https://github.com/johanmeijer/grott)), draws a greyscale dashboard designed for e-ink, and serves it as a PNG. A shell loop on the Kindle downloads and displays it, and the Kindle's buttons switch between today, this week and this month.

| Today | This week | This month |
|---|---|---|
| ![Today](docs/demo-day.png) | ![Week](docs/demo-week.png) | ![Month](docs/demo-month.png) |

*(Screenshots use made-up data, see [Try it without any hardware](#try-it-without-any-hardware).)*

## Features

- **Today:** a 24 hour graph of house use (black line) showing where the power came from at each moment: solar (dark grey), battery (light grey) or grid (white). Solar above the line is spare, going to the battery or the grid.
- **Live figures:** house load, solar, grid import or export, battery state of charge and charge or discharge rate.
- **Today's totals:** energy used, imported and generated, plus how much of your grid import was at the cheap night rate.
- **This week and this month:** one bar per day, totals, daily averages, a comparison with the same point last week or month, and a breakdown of where your energy came from (solar, night rate grid, day rate grid).
- **Buttons:** Home and Next page go forward through today, week and month; Previous page goes back. The display returns to today after 10 minutes.
- **Fast updates:** the server redraws as soon as a new reading arrives, and the Kindle shows it within about 20 seconds.
- **E-ink friendly:** 16 grey levels, partial refreshes with a regular full flash to clear ghosting, axis scaled so the day's peak fills the graph. Designed for a kindle 4
- **Robust:** handles glitch readings, data gaps, Grott's unsigned negative values, and 23 or 25 hour days when the clocks change.

## How it works

```
 Growatt inverter
      |
 ShineWiFi datalogger ---> Grott (intercepts the datalogger's traffic) ---> Growatt cloud
                              |
                              v
                          InfluxDB 2
                              |
                              v
                 render.py (Redraws on new data every 10 s)
                              |
                              v
        /var/www/kindle/kindle.png, kindle-week.png, kindle-month.png
                              |  served by kindle-http.service (port 8080)
                              v
              Kindle running dash.sh (wget + eips, buttons via waitforkey)
```

## What you need

**Tested with:** a Kindle 4 Non-Touch (model D01100, firmware 4.1.3) and a Growatt SPA 3000TL BL AC coupled battery inverter with a ShineWiFi-S datalogger. Other setups should work with some adjustment, see [Other inverters and Kindles](#other-inverters-and-kindles).

- A Growatt inverter with a ShineWiFi (or similar) datalogger.
- [Grott](https://github.com/johanmeijer/grott) collects your data into **InfluxDB 2.x**. This project does not set Grott up for you; follow the Grott wiki for that.
- Some form of Linux-based home server (a Raspberry Pi, a mini PC, or a Proxmox LXC all work) with Python 3.9 or newer.
- A jailbroken Kindle on your WiFi.

## The server

These steps assume Debian or Ubuntu, run as root (or prefix the commands with `sudo`). If Grott and InfluxDB run in a Proxmox LXC, doing this inside the same LXC is simplest.

### 1. Check your data is in InfluxDB

Find your bucket and the field names Grott is writing:

```
influx bucket list
influx query 'import "influxdata/influxdb/schema" schema.measurements(bucket: "solar")'
influx query 'import "influxdata/influxdb/schema" schema.fieldKeys(bucket: "solar")'
```

Replace `solar` with your bucket's name. The measurement is normally your inverter's serial number. If the field list includes `plocaloadtot`, `pcharge1`, `extraacpowertogrid` and `etouser_tod`, the defaults will work as they are. If not, see [Other inverters and Kindles](#other-inverters-and-kindles).

### 2. Install the files

```
apt install -y python3 python3-pil fonts-dejavu-core
git clone https://github.com/<you>/kindle-solar-dashboard.git
cd kindle-solar-dashboard
mkdir -p /opt/kindle-dash /etc/kindle-dash /var/www/kindle
cp server/render.py /opt/kindle-dash/
cp server/config.example.ini /etc/kindle-dash/config.ini
cp server/systemd/kindle-render.service server/systemd/kindle-http.service /etc/systemd/system/
```

### 3. Create a read-only InfluxDB token

The renderer only needs to read your bucket, so give it its own token rather than reusing Grott's. Use the bucket ID from `influx bucket list`:

```
influx auth create --org <your org> --read-bucket <bucket ID> --description kindle-dash
```

Copy the long token from the output into the token file:

```
echo 'PASTE_TOKEN_HERE' > /etc/kindle-dash/token
chmod 600 /etc/kindle-dash/token
```

### 4. Edit the config

Open `/etc/kindle-dash/config.ini`. The settings you will most likely need to change:

| Setting | What to put |
|---|---|
| `[influxdb] org`, `bucket` | The same as in the `[influx]` section of your `grott.ini`. |
| `[influxdb] measurement` | Your inverter serial (from step 1), or leave empty if the bucket only holds one inverter. |
| `[general] timezone` | Your time zone, for example `Europe/London`. |
| `[tariff] night_start`, `night_end` | Your cheap rate window. Leave them as they are if you don't have one; the night band and day vs night figures will just be meaningless. |
| `[tariff] night_clock` | `local` if your cheap hours follow the clock all year. `GMT` if your meter stays on GMT, which moves the window an hour later in summer time. If unsure, ask your supplier. |
| `[output] rotate` | `90` or `270`, depending on which way up the Kindle stands. |

Every other setting is explained in the file itself.

### 5. Preview it

Start the web server, then render a preview of every view into the folder it serves:

```
systemctl daemon-reload
systemctl enable --now kindle-http.service
cd /var/www/kindle && python3 /opt/kindle-dash/render.py --config /etc/kindle-dash/config.ini --preview
```

Open `http://<server IP>:8080/preview-day.png` in a browser. Also try `preview-week-bars.png`, `preview-month-bars.png` and the `-line` versions. If you prefer the line style for the week or month, set `week_graph` or `month_graph` to `line` in the config.

Delete the previews when you're done: `rm /var/www/kindle/preview-*.png`.

### 6. Start the renderer

```
systemctl enable --now kindle-render.service
systemctl status kindle-render --no-pager
```

After a few seconds, `/var/www/kindle/` should contain `kindle.png`, `kindle-week.png` and `kindle-month.png`. They are rotated for the Kindle, so they look sideways in a browser. If anything goes wrong, check `journalctl -u kindle-render -n 30 --no-pager`.

## The Kindle

### 1. Jailbreak it

Follow the guide for your model on the [Kindle Modding wiki](https://kindlemodding.org) (or, for the Kindle 4 and other older models, the [MobileRead legacy hacks thread](https://www.mobileread.com/forums/showthread.php?t=88004)). For a Kindle 4 any firmware works; newer models depend on the firmware version.

### 2. Install USBNetwork and turn on SSH over WiFi

1. Download the USBNetwork package for your model. For the Kindle 4 it's `kindle-usbnetwork-*-k4.zip` from the [legacy hacks thread](https://www.mobileread.com/forums/showthread.php?t=88004) (free account needed). Read its `README_FIRST.txt`.
2. Copy the `update_*_install.bin` file for your model to the top level of the Kindle drive, eject it, then on the Kindle go to Menu, Settings, Menu, **Update Your Kindle**.
3. Plug the Kindle back in. In `usbnet/etc/config`, turn on SSH over WiFi. In older builds the setting is called `K3_WIFI` (it applies to the Kindle 4 too); in newer ones it's `USE_WIFI`:

   ```
   sed -i '' 's/^K3_WIFI="false"/K3_WIFI="true"/' /Volumes/Kindle/usbnet/etc/config
   ```

   (That's the macOS form of `sed`. On Linux, drop the `''`.)
4. Eject the Kindle. On its home screen, open the search bar and enter these one at a time:

   ```
   ;debugOn
   ~usbNetwork
   ;debugOff
   ```

5. Give the Kindle a fixed IP address with a DHCP reservation on your router (or AdGuard, Pi-hole and so on).

### 3. Log in over SSH

The Kindle's root password is derived from its serial number (Settings, Device Info, no spaces):

```
echo fiona$(echo YOURSERIAL | md5 | cut -c 8-11)       # macOS
echo fiona$(echo YOURSERIAL | md5sum | cut -c 8-11)    # Linux
```

Then:

```
ssh root@<kindle IP>
```

If you get "no matching host key type", the Kindle's SSH server is old. Use `ssh -o HostKeyAlgorithms=+ssh-rsa root@<kindle IP>`. Key based login with a modern ed25519 key won't work either for the same reason; use the password, or an RSA key with `-o PubkeyAcceptedAlgorithms=+ssh-rsa`.

Check that the Kindle can reach the server:

```
rm -f /tmp/t.png; wget -O /tmp/t.png http://<server IP>:8080/kindle.png && eips -g /tmp/t.png
```

The dashboard should appear on the screen. If it's upside down, change `rotate` in the server's config and restart `kindle-render`.

### 4. Check the button codes

The default codes are for the Kindle 4. To check yours, run `waitforkey` and press a button; it prints the button's code followed by `1`. Do this for Home, Next page and Previous page (the Kindle 4 has page buttons on both sides, which may give different codes).

### 5. Install the loop

Edit `kindle/dash.sh`: set `BASE` to your server's address, and adjust `NEXT_KEYS` and `PREV_KEYS` if your codes differ. Then copy it to the Kindle from your computer:

```
ssh root@<kindle IP> 'cat > /mnt/us/dash.sh' < kindle/dash.sh
```

### 6. Start it

In an **interactive** SSH session on the Kindle:

```
/etc/init.d/framework stop
sh /mnt/us/dash.sh > /tmp/dash.log 2>&1 &
```

Stopping the framework (the normal Kindle interface) stops it drawing its status bar and battery popups over the dashboard, and stops the screensaver. WiFi normally stays connected. You can now close the SSH session.

Keep the Kindle plugged in.

To stop the dashboard and get the normal Kindle back:

```
pkill -f dash.sh; pkill waitforkey
/etc/init.d/framework start
```

Run these interactively too. If you send `pkill -f dash.sh` as a one line `ssh root@kindle '...'` command, it matches and kills the shell running the command itself.

## Using it

| Button | Action |
|---|---|
| Home, Next page | Today, then this week, then this month, then back to today |
| Previous page | The other way |

The week starts on Monday and the month on the 1st, both at local midnight. After `BACK_AFTER` seconds (600 by default) on the week or month view, the display goes back to today. Set it to `0` in `dash.sh` to stay put.

"No data since HH:MM" over the graph means no new reading has arrived for 5 minutes, usually because the datalogger has stopped reaching Grott.

## Updating

On the server, copy the new `render.py` over the old one and restart: `systemctl restart kindle-render`. On the Kindle, copy the new `dash.sh` across as in Part 2 step 5, then restart the loop interactively:

```
pkill -f dash.sh; pkill waitforkey
sh /mnt/us/dash.sh > /tmp/dash.log 2>&1 &
```

## Other inverters and Kindles

**Inverters.** The default field names are what Grott writes for a Growatt SPA (AC coupled battery) inverter. Other models may name things differently, or not report some of them (a system without a battery has no charge or discharge figures, for example). Map your own names in the `[fields]` section of the config. The power fields are in 0.1 W and the daily energy counters in 0.1 kWh; if yours differ, change `power_scale` and `energy_scale`.

**Kindles.** The image is 800 x 600, rotated to 600 x 800 for a 6" portrait screen like the Kindle 4's. A higher resolution Kindle will still show it, just not at full sharpness. Button codes differ between models (see Part 2 step 4), and some newer models have no buttons at all.

## Try it without any hardware

To see the dashboard, or tweak the look, using made-up data:

```
python3 tools/demo.py /tmp/demo
```

This writes `demo-day.png`, `demo-week.png` and `demo-month.png`. It only needs Pillow and the DejaVu fonts.

## Troubleshooting

| Problem | Fix |
|---|---|
| The Kindle shows its normal interface, or popups appear over the dashboard | Stop the framework: `/etc/init.d/framework stop` |
| Nothing happens after starting `dash.sh` | Check `ps \| grep dash` and `cat /tmp/dash.log` on the Kindle |
| A button does nothing | Check its code with `waitforkey` and add it to `NEXT_KEYS` or `PREV_KEYS` |
| The screen flashes on every check, not just on new data | Your Kindle may lack `cmp`; check with `which cmp` |
| Week or month images are missing | `journalctl -u kindle-render -n 30 --no-pager` on the server |
| "No data since" stays up | Check the datalogger still reaches Grott. A new router often brings its own DNS and DHCP, which breaks the redirect of `server.growatt.com` to Grott. |
| Gaps in the graph | Readings were missing for over `gap_min` minutes. Daily totals stay correct, because they come from the inverter's own counters. |
| Strange spikes | Raise or lower `max_kw`, the threshold above which readings are treated as glitches |

## Known limitations

- The Kindle doesn't start the dashboard by itself after a reboot; start it again over SSH.
- Only one inverter is supported.
- How quickly a change shows is limited by the datalogger, which reports at most once a minute.

## Credits

- [Grott](https://github.com/johanmeijer/grott) by Johan Meijer, which does the hard work of collecting the data.
- The MobileRead community for the Kindle jailbreak and USBNetwork.

## Licence

MIT, see [LICENSE](LICENSE).
