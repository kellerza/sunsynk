import imsize from "markdown-it-imsize";
import IconsResolver from "unplugin-icons/resolver";
import Icons from "unplugin-icons/vite";
import Components from "unplugin-vue-components/vite";
import type { Plugin } from "vite";
import { defineConfig } from "vitepress";

export default defineConfig({
  lang: "en-US",
  title: "Deye/Sunsynk",
  base: "/sunsynk/",
  description: "Take control of your inverter.",
  lastUpdated: true,
  cleanUrls: true,
  head: [
    [
      "link",
      {
        rel: "apple-touch-icon",
        sizes: "180x180",
        href: "/apple-touch-icon.png",
      },
    ],
    [
      "link",
      {
        rel: "icon",
        type: "image/png",
        sizes: "32x32",
        href: "/favicon-32x32.png",
      },
    ],
    [
      "link",
      {
        rel: "icon",
        type: "image/png",
        sizes: "16x16",
        href: "/favicon-16x16.png",
      },
    ],
    [
      "meta",
      { name: "viewport", content: "width=device-width, initial-scale=1.0" },
    ],
  ],
  themeConfig: {
    logo: "/labctl1.svg",
    nav: [
      {
        text: "Getting started",
        link: "/guide/getting-started",
        activeMatch: "/guide/",
      },
      {
        text: "Reference",
        link: "/reference/multi-options",
        activeMatch: "/reference/",
      },
      {
        text: "Examples",
        link: "/examples/overview",
        activeMatch: "/examples/",
      },
    ],
    sidebar: [
      {
        text: "Guide",
        items: [
          {
            text: "Overview",
            link: "/guide/overview",
            items: [
              {
                text: "Tested Inverters",
                link: "/guide/tested-inverters",
              },
            ],
          },
          {
            text: "Getting Started",
            link: "/guide/getting-started",
            items: [
              {
                text: "Deployment Options",
                link: "/guide/deployment-options",
              },
              {
                text: "Adaptors & Wiring",
                link: "/guide/wiring",
              },
              { text: "Sunsynk loggers", link: "/guide/loggers" },
              { text: "Fault Finding", link: "/guide/fault-finding" },
              {
                text: "Standalone Deployment",
                link: "/guide/standalone-deployment",
              },
            ],
          },
          { text: "Energy Management", link: "/guide/energy-management" },
        ],
      },
      {
        text: "Reference",
        items: [
          { text: "Addon options", link: "/reference/multi-options" },
          {
            text: "Sensors",
            link: "/reference/definitions",
            items: [{ text: "Custom sensors", link: "/reference/mysensors" }],
          },
          { text: "Schedules", link: "/reference/schedules" },
        ],
      },
      {
        text: "Examples",
        items: [
          { text: "Overview", link: "/examples/overview" },
          { text: "Visualize Power", link: "/examples/lovelace" },
          { text: "Settings", link: "/examples/lovelace-settings" },
          { text: "Automations", link: "/examples/a-mode" },
          { text: "Templates", link: "/examples/templates" },
        ],
      },
    ],

    editLink: {
      pattern: "https://github.com/kellerza/sunsynk/edit/main/www/docs/:path",
      text: "Edit this page on GitHub",
    },

    socialLinks: [
      { icon: "github", link: "https://github.com/kellerza/sunsynk" },
    ],

    footer: {
      message: "",
      copyright: "Apache 2.0 | Copyright © 2021-2025 Johann Kellerman",
    },

    search: {
      provider: "local",
    },
  },
  markdown: {
    config: (md) => {
      md.use(imsize as any);
    },
  },
  vite: {
    plugins: [
      Icons({
        compiler: "vue3",
        autoInstall: false,
      }) as Plugin,
      Components({
        resolvers: [IconsResolver()],
        // so auto-imported icons work in .md (and script-setup MD)
        include: [/\.vue$/, /\.vue\?vue/, /\.md$/],
      }) as Plugin,
    ],
  },
  sitemap: {
    hostname: "https://kellerza.github.io/sunsynk/",
  },
});
