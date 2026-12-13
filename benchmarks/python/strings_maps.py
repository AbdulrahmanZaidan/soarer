words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
counts = {}
total = 0
for i in range(1_000_000):
    w = words[(i * 7 + i // 3) % len(words)] + str(i % 100)
    counts[w] = counts.get(w, 0) + 1
    total += len(w)
print(len(counts), total)
parts = [str(i) for i in range(200_000)]
joined = ",".join(parts)
back = joined.split(",")
print(len(joined), len(back))
