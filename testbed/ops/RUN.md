# Recording the full dataset

1,072 incidents in six splits over three labs, one lab per topology. Run everything from
the `testbed/` folder. `ops/labs.conf` holds every setting: lab ports (T1 6654, T2 6655,
T3 6656), the data folder (`../data/full`), Python (`../.venv`), the deploy timeout. The
reasoning behind the numbers is in the Claude Doc "IFIP full dataset run plan" (Dec 25).

## 1. Check, plan, install (once)

```sh
bash ops/selftest/run.sh               # fake lab: plan, 4 incidents, kill -9, resume
sudo ops/labctl.sh preflight           # tools, kernel modules, names and ports of the 3 labs
sudo ops/labctl.sh plan                # writes ../data/full/<topology>/manifest.jsonl
sudo PYTHON="$PWD/../.venv/bin/python" ops/install-units.sh
```

The plan (`ops/plan-full.json`) is fixed by its `base_seed`. Running `plan` again gives the
same manifests, and it refuses to overwrite different ones.

The last command installs two systemd templates for this folder: `faultlab-ctrl@t1` (os-ken
on the lab's port, log in `/var/tmp/faultlab/<topology>/controller.jsonl`) and
`faultlab-queue@t1`. Install them again if the repository moves.

## 2. Try each lab

```sh
sudo systemctl start faultlab-ctrl@t2
sudo ops/labctl.sh deploy t2 && sudo ops/labctl.sh health t2
sudo ops/labctl.sh queue t2 --limit 3          # 3 real incidents; they count toward the dataset
../.venv/bin/python -m faultlab.summarize ../data/full/t2-leafspine
```

## 3. Record

```sh
sudo ops/labctl.sh resume                      # clears a STOP or PAUSE file left from earlier
sudo systemctl start faultlab-queue@t1 faultlab-queue@t2 faultlab-queue@t3
```

Each queue needs its controller (`faultlab-ctrl@tN`) and a deployed lab. To carry on by
itself after a reboot, enable the units: `sudo systemctl enable faultlab-ctrl@t1
faultlab-queue@t1` (and t2, t3). The queue then finds the lab gone and redeploys it.

## 4. Watch

```sh
sudo ops/labctl.sh status              # done and planned per split, hours left
sudo ops/labctl.sh status t1           # the same, plus counts per fault type
journalctl -fu faultlab-queue@t1       # live log, also in ../data/full/<topology>/progress.log
```

## 5. Pause or stop

```sh
sudo ops/labctl.sh pause               # all labs wait after the current incident
sudo ops/labctl.sh resume
sudo ops/labctl.sh stop                # all labs exit after the current incident
sudo systemctl stop faultlab-queue@t1  # the same for one lab; takes up to about 4 minutes
```

Pause or stop before any LLM evaluation, and wait until `status` shows it. The queue also
waits by itself while more than 2 GB of GPU memory is in use (`--gpu-guard-mb`), so a model
left loaded blocks the recording instead of running next to it.

## 6. When a queue stops by itself

| Exit | Meaning | What to do |
|---|---|---|
| 0 | Finished, or stopped on request | Nothing |
| 2 | Setup: a second queue, or the controller log holds another lab's switches | Read the journal |
| 3 | The lab is unhealthy after 3 redeploys | `labctl.sh health tN`, fix, `systemctl start faultlab-queue@tN` |
| 4 | Two unclean stops (crash, reboot, kill) within 12 h | Check the machine, then `sudo ops/labctl.sh queue tN --clear-crash-guard --limit 1`, then start the unit |
| 5 | Six failures in a row | Read `.attic/` and the journal |

Failed injections go to `../data/full/<topology>/.attic/`, where dataset loaders skip them,
and are tried once more at a new location. A fault type that fails 3 times in a row is
skipped for the rest of that run.

A redeploy that fails with `interface ... already exists` means a cable between two switches
was left on the host. `labctl.sh destroy tN` removes those since Dec 27.

## 7. If time runs short: 12 fault types

```sh
sudo systemctl stop 'faultlab-queue@*'
echo "QUEUE_EXTRA=\"$(cat ops/cut12.args)\"" | sudo tee -a /etc/faultlab/faultlab.env
sudo systemctl start faultlab-queue@t1 faultlab-queue@t2 faultlab-queue@t3
```

The six cut types stay pending in the manifest. Removing the line brings them back.

## What gets written

`../data/full/<topology>/<id>/` holds the three files of every incident plus
`run_meta.json` (manifest entry, seed, attempt, location partition, load and GPU use at the
start). IDs look like `t1-dev-0042`, and `label.json` carries the split. The splits are
set in [plan-full.json](plan-full.json).
