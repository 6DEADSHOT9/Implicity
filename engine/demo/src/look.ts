import look from "../../../contracts/looks/default.json" with { type: "json" };
import contracts from "../../../contracts/looks/tokens.json" with { type: "json" };

export function applyLook(root: HTMLElement) {
  const cssTokens = {
    ...Object.fromEntries(Object.entries(look.light).map(([name, value]) => [`--${name}`, value])),
    ...contracts.derivedTokens.dimensions,
    ...contracts.derivedTokens.radius[look.radius as keyof typeof contracts.derivedTokens.radius],
    ...contracts.derivedTokens.density[look.density as keyof typeof contracts.derivedTokens.density],
    ...contracts.derivedTokens.textSize[String(look.text_size) as keyof typeof contracts.derivedTokens.textSize].headings,
    "--font-body": `${contracts.typefaces[look.typeface.body as keyof typeof contracts.typefaces].family}, sans-serif`,
  };
  for (const [name, value] of Object.entries(cssTokens)) root.style.setProperty(name, String(value));
}
