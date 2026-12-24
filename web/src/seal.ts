// The pattern of fine lines from a banknote. It is drawn from the books: only if they are right, all lines meet.
const SIZE = 200;

export function seal(wrong: boolean, seed: number): string {
  const lines: string[] = [];
  for (let n = 0; n < 9; n++) {
    let path = "";
    for (let step = 0; step <= 360; step++) {
      const angle = (step / 180) * Math.PI;
      const wave = Math.cos(angle * 12 + (n * Math.PI) / 4.5);
      let radius = 58 + 28 * wave * Math.cos(angle * 3 + 0.4) + 9 * Math.sin(n);
      // A wrong ledger tears the pattern on one side.
      const near = Math.max(0, Math.cos(angle - 0.7 - seed));
      if (wrong) radius += near ** 3 * (n - 4) * 9;
      const x = SIZE / 2 + radius * Math.cos(angle), y = SIZE / 2 + radius * Math.sin(angle);
      path += `${step ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`;
    }
    lines.push(`<path d="${path}"/>`);
  }
  return `<svg class="seal" viewBox="0 0 ${SIZE} ${SIZE}" aria-hidden="true">${lines.join("")}</svg>`;
}
