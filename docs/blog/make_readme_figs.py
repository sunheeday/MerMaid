"""Figures of the ITE351 blog README. Numbers are the ones in the final report (Section V-M)."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams.update({"font.size": 10, "axes.grid": True, "grid.alpha": 0.3, "figure.dpi": 150})
BLUE, ORANGE, GRAY = "#2b6cb0", "#dd6b20", "#718096"

# 1. training curve of the main model
steps = list(range(1000, 10001, 1000))
s1 = [0.861, 0.868, 0.870, 0.863, 0.872, 0.871, 0.873, 0.875, 0.874, 0.874]
s0 = [0.862, 0.867, 0.870, 0.870, 0.871, 0.868, 0.873, 0.872, 0.871, 0.872]
fig, ax = plt.subplots(figsize=(6, 3.2))
ax.plot(steps, s1, "o-", color=BLUE, label="Seed 1 (released, early stop at 8,000)")
ax.plot(steps, s0, "s-", color=ORANGE, label="Seed 0")
ax.set_xlabel("Training step of stage 2"); ax.set_ylabel("Validation ROC-AUC")
ax.legend(loc="lower right"); fig.tight_layout(); fig.savefig("fig_main_training.png"); plt.close(fig)

# 2. adaptation by earlier rides
xs = ["0", "1-3", "4-9", "10+"]
fig, ax = plt.subplots(figsize=(6, 3.4))
for ys, c, m, lab in [([0.641, 0.815, 0.875, 0.895], BLUE, "o", "In-context (history only)"),
                      ([0.665, 0.683, 0.782, 0.850], ORANGE, "s", "Per-vehicle LightGBM (retrained every ride)"),
                      ([0.602, 0.582, 0.554, 0.590], GRAY, "^", "Common model (no personalization)")]:
    ax.plot(xs, ys, marker=m, color=c, label=lab)
    for x, y in zip(xs, ys):
        ax.annotate(f"{y:.3f}", (x, y), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=7, color=c)
ax.set_ylim(0.5, 0.97); ax.set_xlabel("Earlier rides of the passenger"); ax.set_ylabel("Mean ROC-AUC")
ax.legend(loc="lower right", fontsize=8); fig.tight_layout(); fig.savefig("fig_adaptation_by_rides.png"); plt.close(fig)

# 3. cross-attention minus GRU by simulated world
labels = ["2 situations, change every ride", "4 situations, every ride, 400 rides", "4 situations, every ride, rare events",
          "4 situations, change every ride", "4 situations, last 10 rides, drift", "4 situations, last 10 rides",
          "4 situations, every ride, half difference", "1 situation", "4 situations, every ride, 60 rides",
          "4 situations, in blocks", "Base world (20 rides, 128 tokens)"]
vals = [0.022, 0.020, 0.011, 0.009, 0.003, 0.000, 0.000, -0.002, -0.004, -0.011, -0.012]
fig, ax = plt.subplots(figsize=(7, 4.2))
cols = [BLUE if v > 0 else ORANGE for v in vals]
ax.barh(labels[::-1], vals[::-1], color=cols[::-1])
for i, v in enumerate(vals[::-1]):
    ax.text(v + (0.0008 if v >= 0 else -0.0008), i, f"{v:+.3f}", va="center", ha="left" if v >= 0 else "right", fontsize=8)
ax.axvline(0, color="black", lw=0.8); ax.set_xlim(-0.022, 0.03)
ax.set_xlabel("ROC-AUC difference (cross-attention minus GRU)")
fig.tight_layout(); fig.savefig("fig_attention_vs_gru.png"); plt.close(fig)

# 4. gate on real persons
u = [0, 1, 2, 3, 4]
fig, ax = plt.subplots(figsize=(6, 3.2))
ax.plot(u, [0.688, 0.689, 0.695, 0.698, 0.691], "s-", color=ORANGE, label="Always continue (92/200 worse)")
ax.plot(u, [0.688, 0.689, 0.685, 0.680, 0.682], "^-", color=GRAY, label="Always retrain (99/200 worse)")
ax.plot(u, [0.688, 0.685, 0.690, 0.690, 0.694], "o-", color=BLUE, label="Gate (61/200 worse)")
ax.axhline(0.691, ls="--", color="black", lw=0.8, label="Oman rule (0.691)")
ax.set_xticks(u); ax.set_xlabel("Number of updates"); ax.set_ylabel("Test ROC-AUC, mean of 50 splits")
ax.legend(fontsize=7, loc="lower left", ncol=2); fig.tight_layout(); fig.savefig("fig_gate_tudelft.png"); plt.close(fig)

# 5. few labels: LightGBM vs FT-Transformer on MISC 6
x = ["6%", "13%", "25%", "100%"]
fig, ax = plt.subplots(figsize=(6, 3.2))
ax.plot(x, [0.683, 0.686, 0.685, 0.675], "s-", color=ORANGE, label="LightGBM")
ax.plot(x, [0.590, 0.612, 0.644, 0.679], "o-", color=BLUE, label="FT-Transformer")
ax.plot(x, [0.613, 0.629, 0.640, 0.670], "o--", color=BLUE, alpha=0.5, label="FT-Transformer + unlabelled pre-training")
ax.set_xlabel("Share of the 32 sessions with a MISC 6 label"); ax.set_ylabel("ROC-AUC, MISC 6")
ax.legend(fontsize=8, loc="lower right"); fig.tight_layout(); fig.savefig("fig_few_labels.png"); plt.close(fig)
print("ok")
