# 飞书群通知卡片示例

本项目使用飞书自定义机器人 Webhook 发送 Interactive Card（卡片 JSON 2.0 结构）。
日常查新与月度查新共用 `app/adapters/feishu/card.py` 中的统一模板：
标题格式为「业务名称｜执行结果」，标题栏颜色由状态映射：

| 状态 | 标题栏颜色 | 适用场景 |
| --- | --- | --- |
| 查新成功 | green | 标准检索、归档、回写等业务流程成功完成（同一轮多条成功合并为一张卡片） |
| 处理失败 | red | 登录失败、下单/下载/归档/回写/删除失败等运行错误（同一轮多条合并为一张卡片） |
| 待人工处理 | orange | 多结果、未检索到替代标准、无可下载文件、数据异常、结果未确认（同一轮多条合并为一张卡片） |
| 无新增需求 | blue | 日常查新无待处理需求 |

同一轮执行中，标题相同的「待人工处理」「处理失败」卡片按业务与结果类型分别合并为一张：仅 1 条时保持原单条卡片；多条时卡片内以列表逐条列出「标准编号｜原因」（月度查新为「源标准号 → 代替标准号｜原因」），已归档条目附带知识库链接与「（已上传知识库）」标记。

多个底部按钮通过 `column_set`（`flex_mode: flow`）横向排布，桌面端同处一行，窄屏自动换行。

## 原型图

- [浅色模式原型图](notification-cards-preview-light.png)
- [深色模式原型图](notification-cards-preview-dark.png)
- [移动端原型图](notification-cards-preview-mobile.png)
- [HTML 交互预览](notification-cards-preview.html)（浅色 / 深色 / 移动端）

## 在飞书消息卡片搭建工具中预览

1. 打开[飞书卡片搭建工具](https://open.feishu.cn/cardkit)。
2. 新建新版卡片（卡片 JSON 2.0），切换到 JSON 源码/导入入口。
3. 粘贴下方任意一个 **`card` 对象**（从 `{` 到 `}`，不包含 `msg_type` 包装）。
4. 在预览区查看 PC 端、移动端和深浅色模式效果；按钮 URL 使用示例占位地址。

实际通过自定义机器人 Webhook 发送时，请求体为：

```json
{
  "msg_type": "interactive",
  "card": {
    "schema": "2.0",
    "...": "..."
  }
}
```

> 机器人若配置了自定义关键词，请确保关键词为「标准」「查新」「标准查新」之一；卡片标题均包含「标准查新」。签名校验、IP 白名单等安全策略与现有发送方式保持一致。

## 日常查新｜查新成功

标准检索完成并已归档到知识库，包含知识库主按钮和需求表次按钮（同一行分栏布局）。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "日常标准查新｜查新成功"
    },
    "template": "green"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**标准编号**：GB/T 12742-2026\n**标准名称**：自行车检测设备和器具技术要求\n**处理结果**：检索完成，已上传知识库"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "column_set",
        "flex_mode": "flow",
        "horizontal_spacing": "8px",
        "horizontal_align": "left",
        "columns": [
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看知识库"
                },
                "type": "primary",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "pc_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "ios_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "android_url": "https://example.feishu.cn/wiki/wiki_token_example"
                  }
                ]
              }
            ]
          },
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看需求表"
                },
                "type": "default",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
                    "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
                    "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
                    "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example"
                  }
                ]
              }
            ]
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 日常查新｜处理失败

下载阶段失败，只展示标准编号与脱敏后的失败原因。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "日常标准查新｜处理失败"
    },
    "template": "red"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**标准编号**：GB/T 19994-2026\n**失败原因**：下载失败"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看需求表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 日常查新｜待人工处理

检索到多个匹配结果，提示人工处理。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "日常标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**标准编号**：GB/T 19994-2026\n**异常原因**：检索到多个匹配结果"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看需求表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 日常查新｜无新增需求

无待处理需求时发送蓝色卡片，不包含操作按钮。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "日常标准查新｜无新增需求"
    },
    "template": "blue"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**检查结果**：当前暂无待处理的标准查新需求"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜查新成功

包含源标准号、代替标准号、知识库主按钮和标准检索表次按钮（同一行分栏布局）。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜查新成功"
    },
    "template": "green"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：JB/T 8828-2001\n**代替标准号**：JB/T 8828-2025\n**处理结果**：检索完成，已上传知识库"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "column_set",
        "flex_mode": "flow",
        "horizontal_spacing": "8px",
        "horizontal_align": "left",
        "columns": [
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看知识库"
                },
                "type": "primary",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "pc_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "ios_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "android_url": "https://example.feishu.cn/wiki/wiki_token_example"
                  }
                ]
              }
            ]
          },
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看标准检索表"
                },
                "type": "default",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
                  }
                ]
              }
            ]
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜处理失败（已归档但删除旧托管失败）

展示真实失败原因，同时保留已完成的归档结果与查看知识库按钮。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜处理失败"
    },
    "template": "red"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：GB/T 12742-1991\n**代替标准号**：GB/T 12742-2026\n**失败原因**：托管标准管理中未找到源标准\n**处理结果**：已上传知识库"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "column_set",
        "flex_mode": "flow",
        "horizontal_spacing": "8px",
        "horizontal_align": "left",
        "columns": [
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看知识库"
                },
                "type": "primary",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "pc_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "ios_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "android_url": "https://example.feishu.cn/wiki/wiki_token_example"
                  }
                ]
              }
            ]
          },
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看标准检索表"
                },
                "type": "default",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
                  }
                ]
              }
            ]
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜待人工处理（未检索到代替标准）

未检索到代替标准时提示人工处理。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：GB/T 36944-2018\n**代替标准号**：GB/T 36944-2026\n**异常原因**：未检索到代替标准"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看标准检索表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜待人工处理（代替标准号为空）

源标准已作废但代替标准号为空，无可选代替标准号字段。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：GB/T 1-2000\n**异常原因**：代替标准号为空"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看标准检索表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜待人工处理（多个检索结果）

检索到多个匹配结果，提示人工审查。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：GB/T 1-2000\n**代替标准号**：GB/T 1-2020\n**异常原因**：检索到多个匹配结果"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看标准检索表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜待人工处理（标准无可下载文件）

标准页数为 0 或下载文件不可用。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：JB/T 6100-2011\n**代替标准号**：JB/T 6100-2026\n**异常原因**：标准无可下载文件"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看标准检索表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜待人工处理（知识库归档结果未确认）

归档结果未知且已有可展示的知识库链接时，同时展示已完成部分。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**源标准号**：GB/T 3-2000\n**代替标准号**：GB/T 3-2020\n**异常原因**：知识库归档结果未确认\n**处理结果**：已上传知识库"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "column_set",
        "flex_mode": "flow",
        "horizontal_spacing": "8px",
        "horizontal_align": "left",
        "columns": [
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看知识库"
                },
                "type": "primary",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "pc_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "ios_url": "https://example.feishu.cn/wiki/wiki_token_example",
                    "android_url": "https://example.feishu.cn/wiki/wiki_token_example"
                  }
                ]
              }
            ]
          },
          {
            "tag": "column",
            "width": "auto",
            "elements": [
              {
                "tag": "button",
                "text": {
                  "tag": "plain_text",
                  "content": "查看标准检索表"
                },
                "type": "default",
                "behaviors": [
                  {
                    "type": "open_url",
                    "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
                    "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
                  }
                ]
              }
            ]
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 日常查新｜查新成功（5 条合并）

同一轮执行的多条成功标准合并为一张绿色卡片，清单内逐条附知识库链接；5 条全部成功时只发这一张卡片。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "日常标准查新｜查新成功"
    },
    "template": "green"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**处理结果**：本次完成 5 条标准，已上传知识库"
      },
      {
        "tag": "markdown",
        "content": "- [GB/T 12741-2026｜标准名称1](https://example.feishu.cn/wiki/wiki_token_example_1)\n- [GB/T 12742-2026｜标准名称2](https://example.feishu.cn/wiki/wiki_token_example_2)\n- [GB/T 12743-2026｜标准名称3](https://example.feishu.cn/wiki/wiki_token_example_3)\n- [GB/T 12744-2026｜标准名称4](https://example.feishu.cn/wiki/wiki_token_example_4)\n- [GB/T 12745-2026｜标准名称5](https://example.feishu.cn/wiki/wiki_token_example_5)"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看需求表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 月度查新｜查新成功（5 条合并）

同一轮执行的多条月度成功记录合并为一张绿色卡片，清单内逐条附知识库链接；5 条全部成功时只发这一张卡片。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "月度标准查新｜查新成功"
    },
    "template": "green"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**处理结果**：本次完成 5 条标准，已上传知识库"
      },
      {
        "tag": "markdown",
        "content": "- [JB/T 8821-2001 → JB/T 8821-2025](https://example.feishu.cn/wiki/wiki_token_example_1)\n- [JB/T 8822-2001 → JB/T 8822-2025](https://example.feishu.cn/wiki/wiki_token_example_2)\n- [JB/T 8823-2001 → JB/T 8823-2025](https://example.feishu.cn/wiki/wiki_token_example_3)\n- [JB/T 8824-2001 → JB/T 8824-2025](https://example.feishu.cn/wiki/wiki_token_example_4)\n- [JB/T 8825-2001 → JB/T 8825-2025](https://example.feishu.cn/wiki/wiki_token_example_5)"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看标准检索表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_library_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 10:46:32",
          "text_size": "notation"
        }
      }
    ]
  }
}
```

## 日常查新｜待人工处理（3 条同类合并）

同一轮运行中多条待人工处理记录合并为一张橙色卡片（处理失败卡片结构相同，标题栏为红色，汇总行为「本次共 N 条标准处理失败」）。

```json
{
  "schema": "2.0",
  "config": {
    "update_multi": true
  },
  "header": {
    "title": {
      "tag": "plain_text",
      "content": "日常标准查新｜待人工处理"
    },
    "template": "orange"
  },
  "body": {
    "direction": "vertical",
    "padding": "12px 12px 12px 12px",
    "vertical_spacing": "8px",
    "elements": [
      {
        "tag": "markdown",
        "content": "**处理结果**：本次共 3 条标准待人工处理"
      },
      {
        "tag": "markdown",
        "content": "- IEC 61558｜未检索到标准\n- ISO 20567-1-2017｜下单结果未确认，点击服务后未出现预期提示\n- ISO 20567-2-2023｜知识库归档结果未确认"
      },
      {
        "tag": "hr",
        "margin": "4px 0px 4px 0px"
      },
      {
        "tag": "button",
        "text": {
          "tag": "plain_text",
          "content": "查看需求表"
        },
        "type": "default",
        "behaviors": [
          {
            "type": "open_url",
            "default_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "pc_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "ios_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example",
            "android_url": "https://example.feishu.cn/wiki/app_token_example?table=tbl_demand_example"
          }
        ]
      },
      {
        "tag": "div",
        "margin": "4px 0px 0px 0px",
        "text": {
          "tag": "plain_text",
          "content": "北京时间 2026-12-22 11:51:18",
          "text_size": "notation"
        }
      }
    ]
  }
}
```
