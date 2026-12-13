xs = []
seed = 12345
for i in range(2_000_000):
    seed = (seed * 1103515245 + 12345) % 2147483648
    xs.append(seed)
xs.sort()
print(all(xs[i - 1] <= xs[i] for i in range(1, len(xs))), xs[0], xs[-1])
