import { afterEach, describe, expect, it } from "vitest";
import base from "../styles.css?inline";
import tokens from "./tokens.css?raw";
import home from "./shell-and-home.css?raw";
import frame from "./workspace-frame.css?raw";
import onboarding from "./onboarding.css?raw";

// jsdom calculates the cascade but does not evaluate viewport media queries.
// Apply the matching width rules in source order for each regression viewport.
function homeAt(width: number) {
  const sheet = document.createElement("style");
  sheet.textContent = [base, tokens, home, frame, onboarding].join("\n");
  document.head.append(sheet);
  const rules = Array.from(sheet.sheet!.cssRules).flatMap((rule) => {
    if (rule.type !== CSSRule.MEDIA_RULE) return rule.cssText;
    const media = rule as CSSMediaRule;
    const match = /^\((max|min)-width:\s*(\d+)px\)$/.exec(media.media.mediaText);
    if (!match || (match[1] === "max" ? width > Number(match[2]) : width < Number(match[2]))) return [];
    return Array.from(media.cssRules, (child) => child.cssText);
  });
  sheet.textContent = rules.join("\n");
  sheet.dataset.homeStyles = "";
  document.body.innerHTML = `
    <div class="product-app product-app--home">
      <aside class="product-navigation"></aside><main class="start-home">
        <section class="history-section">
          <div class="history-heading-actions"><button class="secondary-button history-data-settings">本地数据</button></div>
          <div class="history-table-header"><span></span><span>会议信息</span></div>
          <div class="history-row"><button class="history-row-open">
            <span class="history-row-main">会议</span><span class="history-row-count">5 段文字</span>
            <span class="history-row-meta history-row-meta--failed">会议记录已保留 · 纪要、索引失败</span>
          </button></div>
        </section>
      </main>
    </div>`;
  return (selector: string) => getComputedStyle(document.querySelector(selector)!);
}

afterEach(() => {
  document.head.querySelector("[data-home-styles]")?.remove();
  document.body.replaceChildren();
});

describe("meeting history at narrow widths", () => {
  it("keeps a separate sidebar track at 800px", () => {
    const css = homeAt(800);
    expect(css(".product-navigation").position).not.toBe("fixed");
    expect(css(".product-app").gridTemplateColumns).not.toBe("1fr");
    document.querySelector(".product-navigation")!.classList.add("is-collapsed");
    expect(css(".product-app").gridTemplateColumns).not.toBe("1fr");
  });

  it("removes desktop headings and keeps the full data button at 390px", () => {
    const css = homeAt(390);
    expect(css(".history-table-header").display).toBe("none");
    expect(css(".history-row-open").gridTemplateColumns).not.toContain("150px");
    expect(css(".history-data-settings").width).not.toMatch(/^(34|36)px$/);
    expect(css(".history-data-settings").fontSize).not.toBe("0px");
  });

  it.each([390, 800, 890, 1440])("allows a long status to wrap at %ipx", (width) => {
    const css = homeAt(width);
    expect(css(".history-row-meta").display).not.toBe("none");
    expect(css(".history-row-meta").whiteSpace).toBe("normal");
  });
});
