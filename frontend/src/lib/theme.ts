// The colour theme: dark is the default, light is chosen with the toggle and remembered in localStorage.
// The inline script in app/layout.tsx applies it before the first paint (no flash of the wrong theme).

export type Theme = "dark" | "light";
export const THEME_KEY = "chatbot0-theme";
/** The browser UI colour (address bar on a phone) per theme: the page background. */
export const THEME_COLORS: Record<Theme, string> = { dark: "#14130F", light: "#F5F1EE" };

export const THEME_SCRIPT = `try{var t=localStorage.getItem(${JSON.stringify(THEME_KEY)});if(t!=="light")t="dark";document.documentElement.dataset.theme=t;var m=document.querySelector('meta[name="theme-color"]');if(m)m.setAttribute("content",t==="light"?${JSON.stringify(THEME_COLORS.light)}:${JSON.stringify(THEME_COLORS.dark)})}catch(e){}`;
