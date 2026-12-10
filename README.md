# An RTOS-Based Agentic System for Proactive Car Sickness Intervention

**Group: MerMaid**, ITE351 AI & Applications, Hanyang University (2026 Fall)

| Name | Department | University | Email |
|---|---|---|---|
| Seunghee Kim | Dept. of Information Systems | Hanyang University | ksh0401@hanyang.ac.kr |
| Yookyung Jung | Dept. of Information Systems | Hanyang University | diesel2580@hanyang.ac.kr |
| Junmin Lee | Dept. of Information Systems | Hanyang University | junemin03@hanyang.ac.kr |
| Hyeokjin Lee | Dept. of Information Systems | Hanyang University | dlgurwls0529@hanyang.ac.kr |

**🎬 Video presentation:**

[![MerMaid Video](https://img.youtube.com/vi/A-uYIhHosXk/0.jpg)](https://youtu.be/A-uYIhHosXk)


**💻 Tech Vlog:** https://rough-shoemaker-ef4.notion.site/MerMaid-42be87c125318192a96ad3d6c74a1d55

**📄 Final report (IEEE, LaTeX):** [docs/MerMaid_Final_Report_1209.pdf](docs/MerMaid_Final_Report_1209.pdf) ([source](docs/MerMaid_Final_Report_1209.tex))

---

## Table of Contents

- [Abstract](#abstract)
- [I. Introduction](#i-introduction)
- [II. Datasets](#ii-datasets)
- [III. Methodology](#iii-methodology)
- [IV. Evaluation & Analysis](#iv-evaluation--analysis)
- [V. Related Work](#v-related-work)
- [VI. Conclusion: Discussion](#vi-conclusion-discussion)
- [Team Roles](#team-roles)
- [Repository Structure](#repository-structure)
- [References](#references)

---

## Abstract

Passengers who watch a screen in a moving car often get carsick, and the sickness builds up over the ride rather than coming from one hard brake. MerMaid is a controller for the car that acts before the passenger feels sick. It runs on QNX OS 8 on a Raspberry Pi 4, reads a 100 Hz motion sensor, and every 10 seconds predicts, for each passenger, how likely that passenger is to turn on each of three comfort aids in the next five minutes: airflow, ambient lighting that shows where the car is moving, and moving dots on the phone screen. It then turns them on in order of cost through devices connected over Bluetooth Low Energy.

The main model is an **in-context model**: an FT-Transformer summarises the current driving situation, and a self-attention model reads the passenger's latest 128 reactions, kept in the car, to adjust the prediction to that person without any per-person training. On held-out synthetic vehicles it lifts the mean ROC-AUC from 0.66 without history to **0.879**, and on the Raspberry Pi one prediction takes **10.3 ms** of the 10-second cycle. Two other models are released through the same cloud hub: a zero-shot risk model of the sickness score and a few-shot per-vehicle LightGBM model whose updates must pass a validation gate. On 17 real participants of the TU Delft dataset, a model trained only on synthetic rides reaches ROC-AUC 0.70 without any real label, against 0.67 for the standard Oman sickness model.

---

## I. Introduction

### A. Motivation

As cars become more automated, passengers, and in the future drivers, spend the ride on phones and in-car screens. This is exactly when motion sickness is worst: the eyes see a still screen while the inner ear feels the car accelerate, brake, and turn. Electric vehicles add their own pattern of motion through strong torque and regenerative braking, which has been linked to more sickness. A car that wants to be a comfortable living space has to deal with this.

Existing help is reactive and works on one device. Apple's Vehicle Motion Cues draw dots on an iPhone screen whenever motion is detected, the same way for everyone. Sickness, however, depends on how much motion has built up over the ride, on rest and re-exposure, and on the person. We wanted a car-side system that decides **when** to help and **which** help to give, for each passenger, and that gets better as it sees how its passengers actually react.

### B. Problem Statement

Given the car's motion so far, and what we know about a passenger, predict whether the passenger will want an intervention within the next five minutes, early enough to act before symptoms appear. Three constraints shape the problem:

1. **The target must keep producing labels after deployment.** A sickness score (MISC) needs the passenger to type a number, which almost nobody does. Every ride, however, records which passenger turned which device on or off. We therefore predict the passenger's **reaction** per device, and keep the sickness-score model as a zero-shot model and as the part we can check against real people.
2. **The model must run on an embedded real-time controller.** Prediction runs on QNX next to 100 Hz sampling, without Python, and the controller output must equal the PC output.
3. **There is no dataset of reactions.** No public data record when a passenger would have turned on a fan or a screen cue, so the first model has to come from a simulator, and the system has to learn from real rides afterwards.

### C. What We Want to See at the End

- The controller samples at 100 Hz without losing samples and decides every 10 seconds, with the model inside the cycle.
- The three interventions switch on in order (airflow, then ambient light, then screen cues) as motion builds up, and per passenger.
- A model trained only on synthetic rides carries over to real passengers at least for the link from motion to sickness.
- Reading a passenger's own history makes the prediction clearly better than a model that treats everyone the same, and it does so after the first few rides.
- New models reach the car safely: only between rides, checksum-verified, and never worse than the model in use on held-out data.

---

## II. Datasets

Every dataset is turned into the same shape: **one row per passenger per 10-second cycle, with 52 feature slots** (49 in use) defined once in `protocol/feature_order.json`. Missing signal groups are stored as NaN, never as zero, because a zero speed or a zero fan level is a real value. All splits are **by person** (and, for the fleet, by vehicle), so no passenger in a validation or test set contributes a row to training.

| Dataset | What it contains | Size | Used for | Training / validation / test |
|---|---|---|---|---|
| Synthetic MISC world (runs v017, v022) | Simulated rides with MISC labels from the Oman model; whole signal groups dropped at random | 120 persons; 480 routes x 4 passengers = 1,920 rides; 286,788 rows (v017), 288,320 rows (v022) | Zero-shot risk model; pre-training of the FT encoder | Person-level 5-fold CV; thresholds on 18 held-out persons (15%) |
| Synthetic reaction world, base (run v028) | Simulated persons with habits who turn devices on and off | 400 persons x 20 rides; **1,209,511 rows**; 46,505 history tokens | Base of the in-context model and of the few-shot LightGBM (600,000 sampled rows) | 340 persons train, 60 persons validation |
| Synthetic fleet (run v028) | 20 vehicles with their own passengers, generated apart from the base persons | 20 vehicles x 48 trips; 80 persons; 2,681 person-rides; 357,276 rows | Evaluation of personalization | Trips 1-24 give history; trips 25-48 are scored (157,817 rows) |
| TU Delft motion sickness dataset [3] | 17 participants, fore-aft motion at 4 amplitudes, rest and re-exposure, MISC every 30 s, MSSQ | 68 sessions; 19,494 rows | Check against real people; gate study; FT vs LightGBM | Person-level 5-fold; for the gate, 50 random splits into 5 test, 4 validation, 8 arriving persons |
| BATON-Sample [9], comma2k19 [8] | Real drives with acceleration, no sickness labels | 15 motion features compared | Calibration of the simulator | Not used for training |
| Board replay rides | Recorded and synthetic trips replayed on the Raspberry Pi | 31-min ride: 186,518 samples; three 12-min rides: 72,000 samples each | Timing and loss checks on QNX | - |

### A. Synthetic Rides and the Reaction World

Our simulator, written in Python, drives synthetic trips made of straight roads, stops, turns, S-curves, roundabouts, hills, and highway, for combustion and electric cars with several regeneration levels. The same trip is replayed with different passengers, seats, and settings (domain randomization), so the model learns that the same motion can lead to different outcomes. For the reaction world, every simulated person has a susceptibility, habits (how early and how readily they reach for each device), and a phone-use pattern, and turns devices on and off during the ride. The descriptions of persons, vehicles, driving situations, and habits were written with the **Claude API** (claude-opus-5-5, structured output) and then fixed in the simulator configuration. The API returns the distributions (a few kilobytes of JSON, a few thousand output tokens), not the individuals; the simulator samples the 400 persons and 20 vehicles from them with a fixed seed.

### B. Labels

The labels come from the reactions with the same rules on the simulator, on the controller, and on the server, so a model trained on the synthetic world and a model updated from real cars share one definition:

- **Positive:** the passenger turned the device on by hand within the next five minutes, or kept an automatic screen cue on for more than 30 s.
- **Negative:** an automatic activation that the passenger turned off within 30 s, or a cycle in which the device could have been turned on and nothing happened for five minutes.
- **Not used:** the minutes before another passenger turned on a shared device, untouched automatic activations of shared devices, two minutes after a manual off, and the last five minutes of a ride.

For the risk model, the label is whether the highest MISC within the next five minutes is at least k, for k = 2 to 6.

### C. Real Data

- **TU Delft [3].** The only real sickness labels. Each participant sat through fore-aft oscillation at one of four amplitudes (1 to 2.5 m/s²), a 10-minute rest, and re-exposure, reporting MISC every 30 s. Only the fore-aft acceleration was measured; the other features that a car would provide are **reconstructed** by replaying each session as a virtual drive at a fixed 50 km/h. The labels are real, these inputs are not.
- **BATON-Sample and comma2k19.** Real driving with acceleration. We used them to calibrate the simulator's motion over 15 features: our first simulator drove about twice as roughly as real drivers, and after calibration the mean Kolmogorov-Smirnov distance to the real distributions fell from **0.38 to 0.14**.

### D. Known Limitations of the Data

- The reaction labels exist only in the simulator until cars upload logs, and the habits were specified by us. Reaction results show how designs compare under our assumptions, not real-world accuracy.
- TU Delft has 17 people and one-axis laboratory motion, so differences between methods have wide uncertainty.

---

## III. Methodology

### A. System Architecture

![System architecture](docs/blog/fig_system_architecture_1209.png)

The system has four areas. The **car** holds the IMU (MPU-6050), the QNX controller on the Raspberry Pi 4, and an ESP32-S3 BLE bridge (the QNX board support package does not support the Pi's onboard Bluetooth). The **passenger devices** are an Android app (dots over any app, manual switches) and a web HUD that shows airflow and the ambient glow. The **hub** is one Amazon S3 bucket. The **training side** is one EC2 instance with a FastAPI log server and the weekly batch, plus a rented GPU (Nebius, one NVIDIA B300) for the in-context model. The car and the training side meet only at the hub: ride logs go up and model releases come down, both started by the car between rides.

### B. The Controller on QNX

![QNX processes](docs/blog/fig_qnx_processes.png)

The controller is seven QNX processes plus a sync script:

| Process | Job | Priority |
|---|---|---|
| P1 Acquisition | 100 Hz IMU or trip replay | 40 |
| P2 Features | ISO 2631-1 filter, 10 s / 1 min / 5 min windows, MSDV, Oman model, 52-slot vector | 30 |
| P3 Inference | Model per registered phone; passenger histories | 20 |
| P4 Policy | Thresholds, hold times, gates, cooldowns, tolerance; reaction labeler | 15 |
| P5 Device manager | Registry, routing, safe off | 14 |
| P6 Communication | UART frames to the BLE bridge | 12 |
| P7 Logger | One SQLite file per ride | 11 / 9 |
| P8 Sync (shell) | Upload, model polling | nice |

QNX features we relied on:

- **Synchronous message passing** (`MsgSend`, `MsgReceive`, `MsgReply`). Receivers copy and reply at once, so P1 never waits for the model.
- **Priority inheritance.** A server runs at its client's priority while it handles a message, so a lower stage cannot hold up sampling.
- **Absolute-time sleep.** P1 sleeps to absolute deadlines on `CLOCK_MONOTONIC`, so the 10 ms period never drifts. The QNX timer rounds up to a 1 ms tick, so P1 always wakes about 1 ms late; the delay is constant and the interval stays 10 ms.
- **Lock-free shared memory.** Raw samples reach the logger through a lock-free ring in shared memory, so a slow SD card never touches the control path.

### C. Features

Each acceleration axis is filtered with the ISO 2631-1 motion sickness weighting (0.1 to 0.5 Hz). Over 10 s, 1 min, and 5 min windows we compute RMS per axis, separate RMS for braking and acceleration (regenerative braking shows up only in braking), jerk, yaw rate, and counts of hard events. Four features carry the accumulated state: **MSDV** since the start of the ride, the **Oman model** score (time constants 66 s and 502 s from TU Delft fits), its slow **sensitization** state, and a reserved sensory-conflict slot. The clock group adds ride time, a re-exposure flag after a rest, and time since the rest. The passenger profile adds the MSSQ score and a sensitivity derived from it.

### D. Three Models, One Output

| Kind | What it is | Personalized by |
|---|---|---|
| **In-context (main), `ctx_attn`** | FT-Transformer encoder + self-attention over the passenger's 128 latest reaction tokens | The passenger's history, read at inference |
| Few-shot, `gbm3` | One LightGBM with the device as an input; per-car candidates chosen by a gate | A per-car model released weekly |
| Zero-shot, `misc5` | Five LightGBM classifiers of P(MISC >= k), k = 2..6 | Questionnaire only |

**Main model.** Stage 1 turns each of the 49 features into a 32-dimensional token; a missing feature gets a learned *missing* token instead of a zero; two transformer layers (4 heads) mix them and a class token gives a 32-dimensional summary *e* of the current situation. Each past reaction is stored as a token [*e*, device one-hot, reaction bit], 36 values. Stage 2 is a two-layer self-attention model (64-dimensional, 4 heads, 71,747 parameters) over the current situation and the 128 latest tokens; the output at the current situation goes through a linear layer and a sigmoid to give the three probabilities. The current situation can attend to similar past situations and read how this passenger reacted then. Weights are exported from PyTorch to a flat float32 file and evaluated by our own C++17 code on QNX, so the car needs no PyTorch.

**Few-shot model and gate.** Each week, for each car with at least five new rides and ten positive events, five candidates are built: A the model in use, B A plus 30 trees, C A with leaves refitted, D the base continued on all the car's rides, E the previous model. A candidate replaces A only if, on the car's latest 20% of rides, its mean ROC-AUC is at least 0.01 higher, no device drops by more than 0.01, and it wins in at least 80% of 200 bootstrap resamples.

### E. Tiered Intervention Policy

| Tier | Device | Max false activations per hour | Hold | Gate |
|---|---|---|---|---|
| 1 Airflow | Shared | 1.0 | 10 s | none |
| 2 Ambient light | Shared (car display) | 0.5 | 1 min | display on |
| 3 Screen dots | The passenger's phone | 0.25 | 2 min | screen on and watched |

Hold times, gates, and the off rule are the same for every model; each release brings its own input and thresholds, picked on its own held-out data:

| Model (run) | Input of tiers 1, 2, 3 | Tier 1 | Tier 2 | Tier 3 | Chosen on |
|---|---|---|---|---|---|
| In-context, main (`ctx_attn`, v032) | P(fan), P(ambient), P(dots) | 0.89 | 0.95 | 0.95 | Scored fleet trips 25-48 |
| Few-shot base (`gbm3`, v034) | P(fan), P(ambient), P(dots) | 0.32 | 0.26 | 0.25 | 60 validation persons |
| Zero-shot (`misc5`, v018) | P(MISC>=3), P(MISC>=4), P(MISC>=4) | 0.46 | 0.47 | 0.54 | Replay on 18 held-out persons; tier 1 keeps detection >= 0.85 |

The values are not comparable between models: the in-context model, which reads the passenger's history, gives probabilities near 1 when it is sure, while `gbm3` predicts the rate of a 10-second row without history and stays low. Costlier interventions need higher confidence and longer confirmation. Shared devices follow the most sensitive passenger present, phones follow their own owner. A device turns off only after its probability stays 0.10 below the threshold for a minute. A manual off within 30 s raises that device's threshold (tolerance = 0.4 tanh(n/6)) and starts a 5-minute cooldown; a manual on lowers it. Thresholds are picked on held-out rides and ship inside each release with their model.

### F. Learning After Deployment

Every ride is logged on the car and uploaded between rides to S3 through a presigned URL; the server verifies it and indexes it as Parquet tables read with DuckDB. Once a week, a batch rebuilds the reaction labels, retrains the common in-context model on a GPU, runs the few-shot gate car by car, checks that the C++ evaluator gives the same outputs as Python for every new model, and publishes immutable releases. Each car polls its assignment, verifies checksums, and switches only between rides, keeping the previous release for rollback.

### G. Passenger-Facing Interfaces

<p>
<img src="docs/blog/hud_right.jpg" width="62%" alt="HUD with a right turn ahead">
<img src="docs/blog/app_cue_stopwatch.jpg" width="17%" alt="Screen dots over another app">
<img src="docs/blog/app_home.jpg" width="17%" alt="App home">
</p>

The HUD (left) shows airflow and a glow on the side the car is moving toward; with a turn signal set, the glow and dots move before the car turns. The Android app (right) draws the dots over any app, shows the state of each tier, and has switches for manual override.

---

## IV. Evaluation & Analysis

**Protocol.** ROC-AUC per device on the cycles in which the passenger could have turned the device on, on cars and passengers held out from training; "mean" is over the three devices. Neural models were trained with two seeds and the table shows the seed chosen on the validation persons with the range over seeds. The gate uses 200 bootstrap resamples; the gate study on real people uses 50 random person splits with four updates each (200 updates). TU Delft results use person-level 5-fold CV and PR-AUC, because positives fall to 1.2% at MISC >= 6.

### A. The Main Model

| Input to stage 2 | Fan | Ambient | Dots | Mean |
|---|---|---|---|---|
| **Own history, latest 128 tokens** | 0.823 | 0.907 | 0.907 | **0.879** |
| No history (stage 1 only) | 0.665 | 0.681 | 0.650 | 0.665 |
| Another passenger's history | 0.589 | 0.610 | 0.510 | 0.570 |
| Reaction bit removed | 0.725 | 0.746 | 0.614 | 0.695 |
| Situation summary removed | 0.764 | 0.871 | 0.891 | 0.842 |

The history is worth about +0.21. Someone else's history is worse than none, so the model reads **whose** history it is; without the reaction bit it loses most of the gain, so it reads **what the passenger did**; and without the situation summary it loses 0.037, so it also uses **in which situation** the passenger reacted.

![Training of the main model](docs/blog/fig_main_training.png)

Training on one B300 took 2.9 minutes; validation ROC-AUC rose from 0.861 to 0.875 and training stopped early at step 8,000.

### B. Which Encoder and Context Model

| Encoder + context | Fan | Ambient | Dots | Mean (two seeds) | No history | One cycle on the Pi |
|---|---|---|---|---|---|---|
| **FT + self-attention (main)** | 0.823 | 0.907 | 0.907 | 0.879 (0.874-0.879) | 0.663 | 10.3 ms |
| MLP + GRU | 0.829 | 0.905 | 0.912 | 0.882 (0.879-0.882) | 0.646 | 43 µs |
| MLP + self-attention | 0.813 | 0.906 | 0.910 | 0.876 (0.872-0.876) | 0.659 | 9.1 ms |
| MLP + cross-attention | 0.805 | 0.898 | 0.909 | 0.871 (0.871-0.878) | 0.667 | 0.18 ms |

All four are within 0.011, about the gap between two seeds, so accuracy alone does not pick one. We chose FT + self-attention because the FT encoder treats a missing signal as its own token (cars differ in which signals they have), attention can look up similar past situations directly, and 10.3 ms is 0.1% of the 10-second cycle. A GPU search of 228 runs supports the choice: with 128 tokens, self-attention with the age of each token reached 0.857, ahead of the GRU (0.853) and cross-attention (0.839).

![Attention vs GRU](docs/blog/fig_attention_vs_gru.png)

When we changed the simulated world, attention beat the GRU by up to 0.022 when a passenger's reaction to a situation changes from ride to ride, and lost by up to 0.012 when it does not. Which world real passengers live in is something only real logs can answer.

### C. Personalization: How Fast It Pays Off

![Adaptation by rides](docs/blog/fig_adaptation_by_rides.png)

| Method (earlier fleet, 20 cars) | Fan | Ambient | Dots |
|---|---|---|---|
| Common LightGBM, no personalization | 0.669 | 0.591 | 0.632 |
| A. Per-car LightGBM, continued on 20 rides | 0.837 | 0.860 | 0.852 |
| B. In-context, no per-car training | 0.882 | 0.904 | 0.873 |

The in-context model is useful after one to three rides of a passenger (0.815), while a per-car model retrained after every ride needs ten or more rides to come close (0.850 vs 0.895).

### D. Why Few-Shot Updates Need a Gate

![Gate on TU Delft](docs/blog/fig_gate_tudelft.png)

| Update rule (TU Delft, MISC >= 4) | Final ROC-AUC | Worse than previous | Largest drop |
|---|---|---|---|
| No update (synthetic base) | 0.688 | - | - |
| Always continue | 0.691 | 92 / 200 | -0.100 |
| Always retrain from base | 0.682 | 99 / 200 | -0.141 |
| **Gate (best of five)** | **0.694** | **61 / 200** | **-0.075** |

With few new people per update, any fixed rule makes the model worse almost half the time. The gate cuts regressions by a third and ends highest, but does not remove them, which is why the car also keeps the previous release.

### E. Synthetic Training vs Real People

| Risk model (TU Delft, MISC >= 4) | ROC-AUC |
|---|---|
| Trained on TU Delft only | 0.63-0.66 |
| Oman model (formula) | 0.67 |
| **Trained on synthetic rides only** | **0.70** |
| Synthetic, then continued on real labels | 0.71-0.72 |

A model that never saw a real label beats both the formula and a model trained on the 17 real people, which supports building the base from synthetic rides. On synthetic test persons, the risk model reaches PR-AUC 0.852 at MISC >= 3 with all signals and 0.840 with only the IMU and clock.

![Few labels](docs/blog/fig_few_labels.png)

With very few real labels (MISC 6, 7 people for training), LightGBM stays at about 0.68 while the FT-Transformer needs all labels to catch up (0.590 to 0.679). On small real data LightGBM is safer; the FT-Transformer is used where a large synthetic set exists, in the in-context model.

### F. On the Board (Raspberry Pi 4, QNX 8.0)

| Item | Measured | Criterion |
|---|---|---|
| 100 Hz sampling (live IMU) | mean 9,999.5 µs, SD 2.0 µs, none over 11 ms | 10 ms |
| Sample loss, 31-min ride in real time | **0 of 186,518** | none |
| 10 s cycle, features to decision | median 0.57 ms, max 2.03 ms | within 10 s |
| Main model: load / one cycle (128 tokens) | 3.6 ms / median 10.3 ms, max 10.4 ms | < 1 s / within 10 s |
| Main model vs PyTorch | max difference 1.19e-7 | < 1e-5 |
| LightGBM, five classifiers: load / cycle for 9 phones | 95 ms / max 0.90 ms | < 1 s / < 10 ms |
| LightGBM vs Python (4,202 rows) | max difference 2.2e-16, decisions 100% equal | < 1e-6 |

### G. What the Results Say, and What They Do Not

- The mechanisms work end to end: real-time sampling, per-passenger prediction, tiered control over BLE, logging, upload, gated releases, and history reading on the board.
- The **reaction** numbers (0.879) come from a simulated world whose habits we wrote; they compare designs, not real-world accuracy.
- The **real** evidence is the TU Delft check (0.70 vs 0.67), on 17 people and with partly reconstructed inputs.
- Whether the interventions reduce sickness was not measured.

---

## V. Related Work

**Research.** Irmak et al. [2] measured how sickness builds and recovers with amplitude and time; we use their Oman time constants and their dataset [3]. Kotian et al. [4] showed that individual sickness can be tracked with two personal parameters, which motivated feeding the model each passenger's history. A deep learning model presented at SAE 2025 [5] predicts the sickness score from vehicle dynamics but predicts a score, not a reaction, and does not run on a car controller. Xie et al. [6] measured the effect of regenerative braking on sickness in EVs, which we reflect in the simulator. Golding's MSSQ-Short [10] initialises each passenger's sensitivity, and Bos et al. [11] showed the value of seeing the outside, the idea behind screen-edge cues.

**Products.** Apple's Vehicle Motion Cues [1] are the reference for our screen dots; ours are decided per passenger by the car and come with two other interventions.

**Tools and libraries.**

| Tool | Use |
|---|---|
| QNX SDP 8.0, QNX OS 8 | Real-time OS on the Raspberry Pi; message passing, priorities |
| LightGBM 4.6.0 [12] | Zero-shot and few-shot models; same C API on the PC and on QNX |
| PyTorch | Training the in-context model (FT-Transformer [13], self-attention [14], GRU [15]) |
| NumPy, pandas | Features, labels, datasets |
| Claude API (Anthropic) | Specification of the synthetic reaction world; simulator calibration proposals (fewer than 10 requests) |
| Nebius GPU (NVIDIA B300) | Training the in-context models (228 comparison runs) |
| FastAPI, DuckDB, boto3 | Log server, Parquet index, S3 access |
| AWS S3, EC2, Terraform | Cloud hub, created and destroyed with one command |
| NimBLE on ESP32-S3 | BLE bridge for up to 9 devices |
| Kotlin, Jetpack Compose | Android passenger app |
| Web Bluetooth | HUD in Chrome |

**Datasets.** TU Delft motion sickness dataset [3], BATON-Sample [9], comma2k19 [8].

---

## VI. Conclusion: Discussion

We built a working loop: a QNX controller that samples, predicts, and controls three interventions per passenger in real time; a hub that collects rides and delivers models safely; and three kinds of model behind one output. The in-context model with an FT-Transformer and self-attention is the main model: it adapts to a passenger after a few rides with no training on the car and fits easily in the 10-second cycle. A model trained only on synthetic rides already carries over to real people for the link from motion to sickness.

**What we learned.**
- **Predict what you can keep measuring.** Switching the target from a sickness score to the passenger's own reactions was the most important design decision: it turns every ride into training data.
- **Test on the target early.** The Pi's Bluetooth was not supported on QNX, QNX parsed some decimals differently, and its timer rounds to 1 ms. We found each of these only on the board.
- **Write shared definitions once.** Messages, BLE IDs, the feature order, and the ride-file schema live in `protocol/` and generate the C++ header; this kept four platforms in agreement as the feature list went from 77 to 52 slots.
- **Updates can make a model worse.** On real people, half of naive updates did; a gate on held-out data is necessary.

**Limitations.** The reaction results come from simulated passengers whose habits we specified; the real labels are 17 people in a lab with partly reconstructed inputs; the four in-context designs are within seed noise of each other; and the effect of the interventions on symptoms was not measured.

**Next steps.** Collect real reaction logs and repeat the comparison of the three model kinds on them; measure whether the interventions reduce symptoms; add EV-specific motion features; and, with consent and aggregation, build a map of road segments where passengers get sick for routing and driving software.

**Cost.** Hardware 285,582 KRW; GPU training 70,000 KRW; Claude API at most about 5,000 KRW (fewer than 10 requests); AWS about 22 USD per month only while running.

---

## Team Roles

| Name | Role | Responsibilities |
|---|---|---|
| Seunghee Kim | Development Manager, Embedded Software Developer, AI Developer | IMU integration and 100 Hz acquisition on QNX; LightGBM and in-context model inference on QNX; main model (FT-Transformer + self-attention) training and C++ evaluator; policy and tolerance; ride logger; cloud hub and sync agent; PC/QNX parity; integration and releases |
| Hyeokjin Lee | AI Developer, Data/Simulation Engineer, User, Customer | Passenger scenarios and requirement validation; TU Delft preprocessing; features, Oman model; simulator and reaction world; label rules; few-shot gate and in-context design; evaluation |
| Yookyung Jung | Software Developer (Back-end), RF Communication Manager | ESP32-S3 BLE bridge; UART/BLE protocol; P5 device manager and P6 communication; heartbeats, reconnection, safe off |
| Junmin Lee | Software Developer (Front-end), UI/UX Designer | Android app (MSSQ setup, screen state, dots overlay, override, dashboard); HUD web display |

---

## Repository Structure

```
.
├── protocol/        # contract shared by all parts: messages, BLE UUIDs, feature order (52 slots), ride schema, C++ generator
├── controller/      # QNX C++17 on Raspberry Pi 4
│   ├── qnx/         # processes P1-P7
│   ├── common/      # portable logic: features, inference (LightGBM, in-context), policy, comm, ride log
│   ├── config/      # policy.json, thresholds.json, imu_mount.json
│   ├── bringup/     # start/stop, deploy, sync agent (P8), UART3
│   └── tests/, tools/
├── firmware/bridge/ # ESP32-S3 BLE <-> UART bridge (Arduino, NimBLE)
├── apps/
│   ├── android/     # passenger app (Kotlin, Jetpack Compose)
│   └── hud-web/     # vehicle display / HUD (Web Bluetooth)
├── server/          # FastAPI log API, S3 storage, Parquet index, reaction labels
├── ml/
│   ├── simulator/   # synthetic rides and reaction world
│   ├── train/       # LightGBM training
│   ├── personal/    # few-shot gate
│   ├── experiments/ # in-context models (context6.py, context7.py, export_ctx.py)
│   ├── realdata/    # TU Delft, BATON, comma2k19 converters
│   ├── verify/      # parity and pipeline checks
│   └── runs.py
└── docs/            # final report (LaTeX, PDF), report_figs/, blog/ (figures of this page)
```

---

## References

1. Apple Inc., "Apple announces new accessibility features, including Eye Tracking, Music Haptics, and Vocal Shortcuts," Apple Newsroom, May 2024.
2. T. Irmak, V. Kotian, R. Happee, K. N. de Winkel, and D. M. Pool, "Amplitude and temporal dynamics of motion sickness," Frontiers in Systems Neuroscience, vol. 16, 866503, 2022.
3. V. Kotian, T. Irmak, R. Happee, K. N. de Winkel, and D. Pool, "Amplitude and temporal dynamics of motion sickness dataset," 4TU.ResearchData, 2022, doi:10.4121/18133973.v1.
4. V. Kotian, D. M. Pool, and R. Happee, "Personalizing motion sickness models: estimation and statistical modeling of individual-specific parameters," Frontiers in Systems Neuroscience, 2025.
5. S. Kolachalama et al., "A deep learning framework for time series prediction of passenger motion sickness based on vehicle dynamics data," SAE Technical Paper 2025-01-8104, 2025.
6. W. Xie, Z. Wang, Y. Jiang, C. Huang, J. Wang, and D. He, "Exploring the effects of regenerative braking and the auditory cues for alleviating motion sickness in electric vehicles," Int. J. Human-Computer Interaction, 2025.
7. C. M. Oman, "Motion sickness: a synthesis and evaluation of the sensory conflict theory," Can. J. Physiol. Pharmacol., vol. 68, no. 2, pp. 294-303, 1990.
8. H. Schafer, E. Santana, A. Haden, and R. Biasini, "A commute in data: the comma2k19 dataset," arXiv:1812.05752, 2018.
9. "BATON" driving dataset (BATON-Sample), Hugging Face, CC BY-NC 4.0.
10. J. F. Golding, "Predicting individual differences in motion sickness susceptibility by questionnaire," Personality and Individual Differences, vol. 41, no. 2, pp. 237-248, 2006.
11. J. E. Bos, S. N. MacKinnon, and A. Patterson, "Motion sickness symptoms in a ship motion simulator: effects of inside, outside, and no view," Aviat. Space Environ. Med., vol. 76, no. 12, pp. 1111-1118, 2005.
12. G. Ke et al., "LightGBM: a highly efficient gradient boosting decision tree," NeurIPS, 2017.
13. Y. Gorishniy, I. Rubachev, V. Khrulkov, and A. Babenko, "Revisiting deep learning models for tabular data," NeurIPS, 2021.
14. A. Vaswani et al., "Attention is all you need," NeurIPS, 2017.
15. K. Cho et al., "Learning phrase representations using RNN encoder-decoder for statistical machine translation," EMNLP, 2014.
16. ISO 2631-1:1997, Mechanical vibration and shock: evaluation of human exposure to whole-body vibration, Part 1.
