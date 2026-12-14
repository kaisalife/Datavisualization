use base64::Engine as _;
use winio::prelude::*;
use crate::api;
use crate::bridge::BridgeMessage;
use crate::messages::MainMessage;
use crate::state::{AppMode, UiState};
use crate::runtime::tokio_handle;
use crate::helpers::{format_conversation_detail, connect_websocket_blocking, filename_from_path, opt_string};
use crate::{Error, MainModel};

/// 文本阅读器支持的扩展名（与前端 _canViewText 保持一致）
const TEXT_VIEW_EXTS: &[&str] = &[
    "txt", "md", "log", "json", "yaml", "yml", "xml",
    "py", "js", "ts", "rs", "toml", "ini", "cfg",
];

/// 文本阅读器单次最多读取的字节数
const TEXT_VIEW_MAX_BYTES: usize = 1024 * 1024;

impl MainModel {
    /// 桥接消息分发
    pub(crate) async fn handle_bridge_action(
        &mut self,
        msg: BridgeMessage,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        println!("[Bridge] 分发 action: {}", msg.action);
        match msg.action.as_str() {
            "sendPrompt" => self.handle_send_prompt(msg.data, sender),
            "optimizeChart" => self.handle_optimize_chart(msg.data, sender),
            "rerunChartCode" => self.handle_rerun_chart_code(msg.data, sender),
            "readTextFile" => self.handle_read_text_file(msg.data),
            "listConversationAssets" => self.handle_list_conversation_assets(msg.data, sender),
            "cancelTask" => self.handle_cancel_task(sender),
            "newChat" => self.handle_new_chat(),
            "loadHistory" => self.handle_load_history(sender),
            "checkBackend" => self.handle_check_backend(sender),
            "loadUiState" => self.handle_load_ui_state(),
            "saveUiState" => self.handle_save_ui_state(msg.data),
            "viewDetail" => self.handle_view_detail(msg.data, sender),
            "deleteConversation" => self.handle_delete_conversation(msg.data, sender),
            "deleteOldest" => self.handle_delete_oldest(msg.data, sender),
            "batchDelete" => self.handle_batch_delete(msg.data, sender),
            "updatePrompt" => self.handle_update_prompt(msg.data, sender),
            "openFolder" => self.handle_open_folder().await,
            "attachFile" => self.handle_attach_file().await,
            "saveDroppedFiles" => self.handle_save_dropped_files(msg.data),
            "selectDb" => self.handle_select_db(msg.data),
            "enableModel" => self.handle_enable_model(msg.data),
            "syncModelConfigs" => self.handle_sync_model_configs(msg.data),
            "toggleSettings" => self.handle_toggle_settings(),
            "saveSettings" => self.handle_save_settings(msg.data),
            "syncDbConfigs" => self.handle_sync_db_configs(msg.data),
            "testDbConfig" => self.handle_test_db_config(msg.data, sender),
            "switchMode" => self.handle_switch_mode(msg.data),
            "completeCode" => self.handle_complete_code(msg.data, sender),
            "openChart" => self.handle_open_chart(msg.data),
            "openChartsDir" => self.handle_open_charts_dir(sender),
            "revealChart" => self.handle_reveal_chart(msg.data, sender),
            "exportChart" => self.handle_export_chart(msg.data, sender).await,
            "exportCharts" => self.handle_export_charts(msg.data, sender).await,
            "saveExportImages" => self.handle_save_export_images(msg.data, sender).await,
            "exportReport" => self.handle_export_report(msg.data, sender).await,
            "previewData" => self.handle_preview_data(msg.data, sender),
            "downloadDataExport" => self.handle_download_data_export(msg.data, sender),
            "saveClipboardImage" => self.handle_save_clipboard_image(msg.data, sender),
            "listSkills" => self.handle_list_skills(sender),
            "loadSkill" => self.handle_load_skill(msg.data, sender),
            "saveSkill" => self.handle_save_skill(msg.data, sender),
            "deleteSkill" => self.handle_delete_skill(msg.data, sender),
            "deleteSkills" => self.handle_delete_skills(msg.data, sender),
            "polishSkill" => self.handle_polish_skill(msg.data, sender),
            _ => {
                println!("[Bridge] 未知 action: {}", msg.action);
                Ok(false)
            }
        }
    }

    // ===== 图表生成 =====

    /// 发送提示词，提交图表生成任务
    fn handle_send_prompt(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        if self.is_generating {
            return Ok(false);
        }
        let prompt = data
            .get("prompt")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let files: Vec<String> = data
            .get("files")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(String::from))
                    .collect()
            })
            .unwrap_or_default();
        let viz_mode_str = data
            .get("vizMode")
            .and_then(|v| v.as_str())
            .unwrap_or("auto");
        let viz_mode = match viz_mode_str {
            "chart" => api::types::VizMode::Chart,
            "scientific" => api::types::VizMode::Scientific,
            _ => api::types::VizMode::Auto,
        };
        let db_name = data.get("dbConfig").and_then(|v| v.as_str());
        let db_config = match db_name {
            Some(name) => match self.settings.db_configs.iter().find(|db| db.name == name) {
                Some(db) => Some(db.to_json_string()),
                None => {
                    self.js_show_toast("未找到该数据库配置，请重新选择", "error");
                    return Ok(true);
                }
            },
            None => None,
        };
        // JSON 里显式传 null 时不能当成“已配置 API”，否则空数据源会被放行到后端
        let api_config = data
            .get("apiConfig")
            .filter(|v| !v.is_null())
            .map(|v| v.to_string());
        let multi_table = data
            .get("multiTable")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);

        if prompt.trim().is_empty() {
            self.js_add_message("assistant", "请输入分析需求。");
            return Ok(true);
        }
        if files.is_empty() && db_config.is_none() && api_config.is_none() {
            self.js_add_message("assistant", "请先选择数据文件、数据库或 API。");
            return Ok(true);
        }

        self.files = files.clone();
        self.js_start_task_message("正在提交分析任务，首先对数据进行质量检查和清洗，然后基于数据特征生成可视化方案。");
        self.is_generating = true;
        self.js_set_generating(true);
        self.js_set_status("提交中...");

        let client = self.client.clone();
        let sender = sender.clone();
        let model_cfg = self.settings.active_model_config();
        let (model_url, model_type, model_api_key) = match &model_cfg {
            Some(m) => (Some(m.model_url.clone()), Some(m.model_type.clone()), Some(m.model_api_key.clone())),
            None => (None, None, None),
        };
        let mcp_prompt = self.settings.mcp_prompt.clone();
        let skill_prompt = self.settings.skill_prompt.clone();
        let config = data
            .get("config")
            .and_then(|v| v.as_str())
            .map(String::from);

        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                let request = api::types::GenerateChartRequest {
                    file_paths: files,
                    user_prompt: prompt,
                    viz_mode,
                    db_config,
                    api_config,
                    config,
                    model_url,
                    model_type,
                    model_api_key,
                    mcp_prompt,
                    skill_prompt,
                    multi_table,
                };
                match client.generate_chart(&request).await {
                    Ok(resp) => {
                        let task_id = resp.task_id.clone();
                        sender.post(MainMessage::AppendLog(format!("任务已提交: {}", task_id)));
                        sender.post(MainMessage::SetStatus("生成中...".to_string()));
                        sender.post(MainMessage::TaskStarted(task_id.clone()));
                        Self::watch_task_flow(
                            &client,
                            &sender,
                            &task_id,
                            resp.conversation_id.clone(),
                        )
                        .await;
                    }
                    Err(e) => {
                        sender.post(MainMessage::TaskFailed(format!("提交失败: {}", e)));
                    }
                }
            });
        });
        Ok(true)
    }

    /// 提交任务后的统一收尾：WS 等待优先，失败回退轮询，结果统一转 MainMessage。
    ///
    /// 图表生成与单图优化共用（响应结构一致：GenerateChartResponse → TaskCompleted）。
    async fn watch_task_flow(
        client: &api::client::ApiClient,
        sender: &ComponentSender<MainModel>,
        task_id: &str,
        conversation_id: Option<String>,
    ) {
        if let Some(cid) = conversation_id {
            if !cid.is_empty() {
                sender.post(MainMessage::ConversationAssigned(cid));
            }
        }
        let ws_url = client.ws_task_url(task_id);
        let api_key = client.api_key().to_string();
        let event_sender = sender.clone();
        let ws_task = tokio::task::spawn_blocking(move || {
            connect_websocket_blocking(&ws_url, &api_key, move |event| {
                event_sender.post(MainMessage::ChartReady(event));
            })
        });
        let ws_result =
            tokio::time::timeout(std::time::Duration::from_secs(300), ws_task).await;
        let mut need_poll = false;
        match ws_result {
            Ok(Ok(Ok(notification))) => {
                if notification.status == "success" {
                    let (html_files, charts, codes, agent_logs, context_cards) = match notification.result {
                        Some(r) => (r.html_file_paths, r.charts, r.codes, r.agent_logs, r.context_cards),
                        None => (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new()),
                    };
                    for log in agent_logs {
                        sender.post(MainMessage::AppendLog(log));
                    }
                    sender.post(MainMessage::TaskCompleted {
                        charts, html_files, codes, context_cards,
                    });
                } else if notification.status == "cancelled" {
                    sender.post(MainMessage::TaskCancelled);
                } else {
                    let err = notification.error.unwrap_or_else(|| "任务失败".to_string());
                    sender.post(MainMessage::TaskFailed(format!("任务失败: {}", err)));
                }
            }
            Ok(Ok(Err(e))) => {
                sender.post(MainMessage::AppendLog(format!(
                    "WebSocket 等待失败，回退到轮询: {}",
                    e
                )));
                need_poll = true;
            }
            Ok(Err(_)) => {
                sender.post(MainMessage::AppendLog(
                    "WebSocket 任务异常退出，回退到轮询".to_string(),
                ));
                need_poll = true;
            }
            Err(_) => {
                sender.post(MainMessage::AppendLog(
                    "WebSocket 等待超时（5 分钟），回退到轮询".to_string(),
                ));
                need_poll = true;
            }
        }
        if need_poll {
            match client
                .poll_task_until_done(task_id, |elapsed| {
                    let percent = ((elapsed as f64 / 300.0) * 100.0).min(95.0);
                    sender.post(MainMessage::SetProgress {
                        percent,
                        text: format!("生成中... 已等待 {}s", elapsed),
                    });
                })
                .await
            {
                Ok(task_resp) => {
                    use api::types::TaskStatus;
                    match task_resp.status {
                        TaskStatus::Success => {
                            let (html_files, charts, codes, agent_logs, context_cards) = match task_resp.result {
                                Some(r) => (r.html_file_paths, r.charts, r.codes, r.agent_logs, r.context_cards),
                                None => (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new()),
                            };
                            for log in agent_logs {
                                sender.post(MainMessage::AppendLog(log));
                            }
                            sender.post(MainMessage::TaskCompleted {
                                charts, html_files, codes, context_cards,
                            });
                        }
                        TaskStatus::Cancelled => {
                            sender.post(MainMessage::TaskCancelled);
                        }
                        _ => {
                            let err = task_resp.error.unwrap_or_else(|| "任务失败".to_string());
                            sender.post(MainMessage::TaskFailed(format!("任务失败: {}", err)));
                        }
                    }
                }
                Err(e) => {
                    sender.post(MainMessage::TaskFailed(format!("轮询失败: {}", e)));
                }
            }
        }
    }

    /// 当前对话的图表资产（含优化版本链）
    fn handle_list_conversation_assets(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let conversation_id = data
            .get("conversationId")
            .and_then(|v| v.as_str())
            .map(String::from)
            .filter(|s| !s.is_empty())
            .or_else(|| self.conversation_id.clone());

        let Some(conversation_id) = conversation_id else {
            return self.handle_conversation_assets_loaded(
                api::types::ConversationAssetsResponse {
                    conversation_id: String::new(),
                    task_id: None,
                    assets: Vec::new(),
                },
            );
        };

        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.get_conversation_assets(&conversation_id).await {
                    Ok(resp) => sender.post(MainMessage::ConversationAssetsLoaded(resp)),
                    Err(e) => {
                        // 失败也要结束 loading 状态，避免资产面板一直转圈
                        sender.post(MainMessage::ConversationAssetsLoaded(
                            api::types::ConversationAssetsResponse {
                                conversation_id: conversation_id.clone(),
                                task_id: None,
                                assets: Vec::new(),
                            },
                        ));
                        sender.post(MainMessage::ShowToast {
                            message: format!("加载图表资产失败: {}", e),
                            toast_type: "error".to_string(),
                        });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 单图二次优化：对选中图表按优化指令重渲染（不重跑数据接入与规划）
    fn handle_optimize_chart(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        if self.is_generating {
            return Ok(false);
        }
        let chart_id = data
            .get("chartId")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let prompt = data
            .get("prompt")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();

        if chart_id.is_empty() {
            self.js_add_message("assistant", "请先选择要优化的图表卡片。");
            return Ok(true);
        }
        if prompt.trim().is_empty() {
            self.js_add_message("assistant", "请输入优化指令。");
            return Ok(true);
        }

        self.js_start_task_message(&format!(
            "正在优化图表 {}，只调整图形实现，不重新读取数据与规划。",
            chart_id
        ));
        self.is_generating = true;
        self.js_set_generating(true);
        self.js_set_status("优化中...");

        let client = self.client.clone();
        let sender = sender.clone();
        let model_cfg = self.settings.active_model_config();
        let (model_url, model_type, model_api_key) = match &model_cfg {
            Some(m) => (Some(m.model_url.clone()), Some(m.model_type.clone()), Some(m.model_api_key.clone())),
            None => (None, None, None),
        };
        let config = data
            .get("config")
            .and_then(|v| v.as_str())
            .map(String::from);

        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                let request = api::types::OptimizeChartRequest {
                    chart_id,
                    user_prompt: prompt,
                    config,
                    model_url,
                    model_type,
                    model_api_key,
                };
                match client.optimize_chart(&request).await {
                    Ok(resp) => {
                        let task_id = resp.task_id.clone();
                        sender.post(MainMessage::AppendLog(format!("优化任务已提交: {}", task_id)));
                        sender.post(MainMessage::TaskStarted(task_id.clone()));
                        Self::watch_task_flow(
                            &client,
                            &sender,
                            &task_id,
                            resp.conversation_id.clone(),
                        )
                        .await;
                    }
                    Err(e) => {
                        sender.post(MainMessage::TaskFailed(format!("提交失败: {}", e)));
                    }
                }
            });
        });
        Ok(true)
    }

    /// 编辑代码重渲染：按用户修改后的生成代码重新执行（无 LLM，不重跑规划）。
    fn handle_rerun_chart_code(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        if self.is_generating {
            return Ok(false);
        }
        let chart_id = data
            .get("chartId")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let code = data
            .get("code")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();

        if chart_id.is_empty() {
            self.js_add_message("assistant", "缺少图表 ID，无法重渲染。");
            return Ok(true);
        }
        if code.trim().is_empty() {
            self.js_add_message("assistant", "编辑后的代码为空，请先在代码面板修改。");
            return Ok(true);
        }

        self.js_start_task_message(&format!(
            "正在按编辑后的代码重渲染 {}（不调用模型，原图保留）。",
            chart_id
        ));
        self.is_generating = true;
        self.js_set_generating(true);
        self.js_set_status("重渲染中...");

        let client = self.client.clone();
        let sender = sender.clone();

        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.rerun_chart_code(&chart_id, &code).await {
                    Ok(resp) => {
                        let task_id = resp.task_id.clone();
                        sender.post(MainMessage::AppendLog(format!(
                            "重渲染任务已提交: {}",
                            task_id
                        )));
                        sender.post(MainMessage::TaskStarted(task_id.clone()));
                        Self::watch_task_flow(
                            &client,
                            &sender,
                            &task_id,
                            resp.conversation_id.clone(),
                        )
                        .await;
                    }
                    Err(e) => {
                        sender.post(MainMessage::TaskFailed(format!("提交失败: {}", e)));
                    }
                }
            });
        });
        Ok(true)
    }

    /// 读取工作区文本文件内容（文本阅读器，FR-62），结果经 JS 回调展示。
    fn handle_read_text_file(
        &mut self,
        data: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let path = data
            .get("path")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let payload = if path.is_empty() {
            serde_json::json!({ "error": "缺少文件路径" })
        } else {
            let p = std::path::Path::new(&path);
            let ext_ok = p
                .extension()
                .and_then(|e| e.to_str())
                .map(|e| TEXT_VIEW_EXTS.contains(&e.to_ascii_lowercase().as_str()))
                .unwrap_or(false);
            if !ext_ok {
                serde_json::json!({ "error": "该文件类型不支持文本查看" })
            } else if !p.is_file() {
                serde_json::json!({ "error": "文件不存在或已被移动" })
            } else {
                match std::fs::read(p) {
                    Ok(bytes) => {
                        let truncated = bytes.len() > TEXT_VIEW_MAX_BYTES;
                        let view = if truncated {
                            &bytes[..TEXT_VIEW_MAX_BYTES]
                        } else {
                            &bytes[..]
                        };
                        let mut content = String::from_utf8_lossy(view).to_string();
                        if truncated {
                            content.push_str("\n\n… 文件较大，仅显示前 1MB");
                        }
                        let name = p
                            .file_name()
                            .and_then(|n| n.to_str())
                            .unwrap_or("文件")
                            .to_string();
                        serde_json::json!({ "path": path, "name": name, "content": content })
                    }
                    Err(e) => serde_json::json!({ "error": format!("读取失败: {}", e) }),
                }
            }
        };
        self.js_show_text_file(&payload.to_string());
        Ok(true)
    }

    /// 请求数据预览（调用 /api/data-profile，不启动图表任务）
    fn handle_preview_data(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let files: Vec<String> = data
            .get("files")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(String::from))
                    .collect()
            })
            .unwrap_or_default();
        let db_config = match data.get("dbConfig").and_then(|v| v.as_str()) {
            Some(name) => match self.settings.db_configs.iter().find(|db| db.name == name) {
                Some(db) => Some(db.to_json_string()),
                None => {
                    self.js_show_toast("未找到该数据库配置", "error");
                    return Ok(true);
                }
            },
            None => None,
        };
        let api_config = data
            .get("apiConfig")
            .filter(|v| !v.is_null())
            .map(|v| v.to_string());
        if files.is_empty() && db_config.is_none() && api_config.is_none() {
            self.js_show_toast("请先选择数据文件、数据库或 API 数据源", "info");
            return Ok(true);
        }

        let hint = data
            .get("hint")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let multi_table = data
            .get("multiTable")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        let model_cfg = self.settings.active_model_config();
        let (model_url, model_api_key) = match &model_cfg {
            Some(m) => (Some(m.model_url.clone()), Some(m.model_api_key.clone())),
            None => (None, None),
        };

        let client = self.client.clone();
        let sender = sender.clone();
        sender.post(MainMessage::SetStatus("解析数据...".to_string()));
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                let result = client
                    .data_profile(
                        &files,
                        &hint,
                        multi_table,
                        db_config.as_deref(),
                        api_config.as_deref(),
                        model_url.as_deref(),
                        model_api_key.as_deref(),
                    )
                    .await;
                match result {
                    Ok(profile) => {
                        sender.post(MainMessage::DataProfileLoaded(profile));
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast {
                            message: format!("数据预览失败: {}", e),
                            toast_type: "error".to_string(),
                        });
                    }
                }
                sender.post(MainMessage::SetStatus("就绪".to_string()));
            });
        });
        Ok(true)
    }

    /// 剪贴板图片落盘后加入 JS 文件列表
    pub(crate) fn handle_clipboard_image_saved(
        &mut self,
        path: String,
    ) -> std::result::Result<bool, Error> {
        self.js_add_clipboard_file(&path);
        self.js_show_toast("已从剪贴板添加图片", "success");
        Ok(true)
    }

    /// 面板收到数据预览后转发给 JS 渲染
    pub(crate) fn handle_data_profile_loaded(
        &mut self,
        profile: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&profile).unwrap_or_else(|_| "{}".to_string());
        self.js_show_data_preview(&json);
        Ok(true)
    }

    /// 单张图表完成（首图先出，批次 4-E）：转发给 JS 预渲染进任务消息
    pub(crate) fn handle_chart_ready(
        &mut self,
        event: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&event).unwrap_or_else(|_| "{}".to_string());
        self.js_chart_ready(&json);
        Ok(true)
    }

    /// 下载数据预览导出的 CSV / ZIP 到系统下载目录
    fn handle_download_data_export(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let url = data.get("url").and_then(|v| v.as_str()).unwrap_or("");
        if !url.starts_with("/api/data-profile/export")
            && !url.starts_with("/api/chart-data/")
            && !url.starts_with("/api/chart-bundle/")
        {
            self.js_show_toast("导出地址无效", "error");
            return Ok(true);
        }
        let raw_name = data
            .get("filename")
            .and_then(|v| v.as_str())
            .unwrap_or("export.csv");
        // 只取 basename + 过滤 Windows 非法字符，防止写到下载目录之外
        let base = std::path::Path::new(raw_name)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("export.csv");
        let safe_name: String = base
            .chars()
            .map(|c| if "\\/:*?\"<>|".contains(c) { '_' } else { c })
            .collect();
        let mut safe_name = if safe_name.trim().is_empty() {
            "export.csv".to_string()
        } else {
            safe_name
        };
        // Windows 保留设备名（CON/NUL/COM1…）与结尾的点/空格不能直接落盘
        let stem_upper = std::path::Path::new(&safe_name)
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_uppercase();
        let reserved = [
            "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7",
            "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
        ];
        if reserved.contains(&stem_upper.as_str())
            || safe_name.ends_with('.')
            || safe_name.ends_with(' ')
        {
            safe_name = format!("_{}", safe_name);
        }

        let client = self.client.clone();
        let sender = sender.clone();
        let url = url.to_string();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.download_export(&url).await {
                    Ok(bytes) => {
                        let dir = std::env::var_os("USERPROFILE")
                            .map(std::path::PathBuf::from)
                            .map(|p| p.join("Downloads"))
                            .unwrap_or_else(std::env::temp_dir);
                        if let Err(e) = std::fs::create_dir_all(&dir) {
                            sender.post(MainMessage::ShowToast {
                                message: format!("创建下载目录失败: {}", e),
                                toast_type: "error".to_string(),
                            });
                            return;
                        }
                        let mut target = dir.join(&safe_name);
                        if target.exists() {
                            let stem = std::path::Path::new(&safe_name)
                                .file_stem()
                                .and_then(|s| s.to_str())
                                .unwrap_or("export");
                            let ext = std::path::Path::new(&safe_name)
                                .extension()
                                .and_then(|s| s.to_str())
                                .unwrap_or("");
                            for i in 1..1000 {
                                let candidate = if ext.is_empty() {
                                    format!("{}_{}", stem, i)
                                } else {
                                    format!("{}_{}.{}", stem, i, ext)
                                };
                                target = dir.join(candidate);
                                if !target.exists() {
                                    break;
                                }
                            }
                        }
                        match std::fs::write(&target, bytes) {
                            Ok(_) => sender.post(MainMessage::ShowToast {
                                message: format!("已保存到 {}", target.display()),
                                toast_type: "success".to_string(),
                            }),
                            Err(e) => sender.post(MainMessage::ShowToast {
                                message: format!("保存失败: {}", e),
                                toast_type: "error".to_string(),
                            }),
                        }
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast {
                            message: format!("下载失败: {}", e),
                            toast_type: "error".to_string(),
                        });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 把剪贴板里的图片（data URL）落到临时目录，再交给 JS 加入文件列表
    fn handle_save_clipboard_image(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let data_url = data
            .get("dataUrl")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        if !data_url.starts_with("data:image/") {
            self.js_show_toast("剪贴板内容不是图片", "error");
            return Ok(true);
        }
        let (meta, encoded) = match data_url.split_once(',') {
            Some(parts) => parts,
            None => {
                self.js_show_toast("剪贴板图片格式无效", "error");
                return Ok(true);
            }
        };
        let mime = meta.trim_start_matches("data:").split(';').next().unwrap_or("");
        let ext = match mime {
            "image/png" => "png",
            "image/jpeg" => "jpg",
            "image/webp" => "webp",
            "image/bmp" => "bmp",
            "image/gif" => "gif",
            "image/tiff" => "tiff",
            "image/avif" => "avif",
            "image/heic" => "heic",
            "image/heif" => "heif",
            _ => {
                self.js_show_toast("不支持的剪贴板图片格式", "error");
                return Ok(true);
            }
        };
        let encoded: String = encoded.chars().filter(|c| !c.is_whitespace()).collect();
        // base64 编码后约 4/3 倍；限制解码前长度，避免桥接 16MB 上限被打满
        if encoded.len() > 12 * 1024 * 1024 {
            self.js_show_toast("剪贴板图片过大（上限 8MB）", "error");
            return Ok(true);
        }
        let bytes = match base64::engine::general_purpose::STANDARD.decode(&encoded) {
            Ok(bytes) => bytes,
            Err(_) => {
                self.js_show_toast("剪贴板图片解码失败", "error");
                return Ok(true);
            }
        };
        if bytes.is_empty() {
            self.js_show_toast("剪贴板图片为空", "error");
            return Ok(true);
        }
        if bytes.len() > 8 * 1024 * 1024 {
            self.js_show_toast("剪贴板图片过大（上限 8MB）", "error");
            return Ok(true);
        }

        let dir = std::env::temp_dir().join("datavisual_clipboard");
        if let Err(e) = std::fs::create_dir_all(&dir) {
            self.js_show_toast(&format!("创建临时目录失败: {}", e), "error");
            return Ok(true);
        }
        let name = format!(
            "clip_{}.{}",
            chrono::Local::now().format("%Y%m%d_%H%M%S%9f"),
            ext
        );
        let path = dir.join(name);
        match std::fs::write(&path, bytes) {
            Ok(_) => sender.post(MainMessage::ClipboardImageSaved(
                path.to_string_lossy().to_string(),
            )),
            Err(e) => {
                sender.post(MainMessage::ShowToast {
                    message: format!("保存剪贴板图片失败: {}", e),
                    toast_type: "error".to_string(),
                });
            }
        }
        Ok(true)
    }

    /// 取消当前生成任务
    fn handle_cancel_task(&mut self, sender: &ComponentSender<MainModel>) -> std::result::Result<bool, Error> {
        if !self.is_generating {
            return Ok(false);
        }
        if let Some(task_id) = &self.task_id {
            let client = self.client.clone();
            let task_id = task_id.clone();
            std::thread::spawn(move || {
                let handle = tokio_handle();
                handle.block_on(async move {
                    let url = format!("{}/api/task/{}/cancel", client.base_url(), task_id);
                    let _ = client.raw_post(&url).await;
                });
            });
        }
        self.is_generating = false;
        self.task_id = None;
        self.js_set_generating(false);
        self.js_cancel_task();
        self.js_set_status("已取消");
        Ok(true)
    }

    // ===== 文件操作 =====

    /// 打开文件夹并扫描数据文件
    pub(crate) async fn handle_open_folder(&mut self) -> std::result::Result<bool, Error> {
        if let Some(p) = FileBox::new()
            .title("选择数据文件夹")
            .open_folder(&self.window)?
            .await?
        {
            let mut found = Vec::new();
            let exts = [
                "xlsx", "xls", "xlsm", "csv", "tsv", "json", "jsonl", "parquet", "pdf",
                "docx", "doc", "pptx", "txt", "md", "log", "html", "htm", "py",
                "png", "jpg", "jpeg", "webp", "gif", "bmp", "tif", "tiff", "avif", "heic", "heif",
            ];
            if let Ok(entries) = std::fs::read_dir(&p) {
                for entry in entries.flatten() {
                    if let Some(ext) = entry.path().extension().and_then(|e| e.to_str()) {
                        if exts.contains(&ext.to_lowercase().as_str()) {
                            if let Some(s) = entry.path().to_str() {
                                found.push(s.to_string());
                            }
                        }
                    }
                }
            }
            found.sort();
            self.project_files = found.clone();
            let proj_name = p
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("项目")
                .to_string();
            self.js(&format!(
                "state.projectName='{}'",
                Self::js_escape(&proj_name)
            ));
            let file_pairs: Vec<(String, String)> = found
                .iter()
                .map(|p| (p.clone(), filename_from_path(p)))
                .collect();
            self.js_set_file_list(&file_pairs);
            self.js_show_toast(
                &format!("已打开文件夹，发现 {} 个数据文件。", file_pairs.len()),
                "success",
            );
        }
        Ok(true)
    }

    /// 打开文件对话框附加文件。
    /// 聊天模式支持多选（Excel 多表对比、批量图片/PDF）；代码补全仍只选一个 .py。
    pub(crate) async fn handle_attach_file(&mut self) -> std::result::Result<bool, Error> {
        if self.app_mode == AppMode::Chat {
            let file_box = FileBox::new()
                .title("选择数据文件（可多选）")
                .add_filter(("表格 / 数据文件", "*.xlsx;*.xls;*.xlsm;*.csv;*.tsv;*.json;*.jsonl;*.parquet"))
                .add_filter(("图片（表格识别）", "*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp;*.tif;*.tiff;*.avif;*.heic;*.heif"))
                .add_filter(("PDF / 文档", "*.pdf;*.docx;*.doc;*.pptx;*.html;*.htm;*.md;*.txt;*.log"))
                .add_filter(("所有文件", "*.*"));
            let paths = file_box.open_multiple(&self.window)?.await?;
            if !paths.is_empty() {
                let mut added = Vec::new();
                for p in paths {
                    let path_str = p.to_string_lossy().into_owned();
                    self.js_add_file(&path_str);
                    added.push(filename_from_path(&path_str));
                }
                let message = if added.len() == 1 {
                    format!("已添加文件: {}", added[0])
                } else {
                    let preview = added.iter().take(3).cloned().collect::<Vec<_>>().join("、");
                    if added.len() > 3 {
                        format!("已添加 {} 个文件: {} 等", added.len(), preview)
                    } else {
                        format!("已添加 {} 个文件: {}", added.len(), preview)
                    }
                };
                self.js_show_toast(&message, "success");
            }
        } else {
            let file_box = FileBox::new()
                .title("选择 Python 文件")
                .add_filter(("Python 文件", "*.py"))
                .add_filter(("所有文件", "*.*"));
            if let Some(p) = file_box.open(&self.window)?.await? {
                let path_str = p.to_string_lossy().into_owned();
                self.js_add_file(&path_str);
                self.js_show_toast(
                    &format!("已添加文件: {}", filename_from_path(&path_str)),
                    "success",
                );
            }
        }
        Ok(true)
    }

    /// 拖拽文件：WebView 只能拿到 File 内容，这里把 data URL 落到临时目录后
    /// 按普通本地文件加入对话。单次总量 8MB，超过时前端会改用系统文件选择框。
    fn handle_save_dropped_files(
        &mut self,
        data: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let items = data
            .get("files")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        if items.is_empty() {
            self.js_show_toast("没有收到可添加的文件", "error");
            return Ok(true);
        }
        let dir = std::env::temp_dir().join("datavisual_drop");
        if let Err(e) = std::fs::create_dir_all(&dir) {
            self.js_show_toast(&format!("创建临时目录失败: {}", e), "error");
            return Ok(true);
        }
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0);
        let mut saved = Vec::new();
        let mut failed = 0usize;
        for (index, item) in items.iter().enumerate() {
            let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("dropped_file");
            let data_url = item.get("dataUrl").and_then(|v| v.as_str()).unwrap_or("");
            let Some((_, encoded)) = data_url.split_once(',') else {
                failed += 1;
                continue;
            };
            // 桥接 body 上限 16MB；base64 解码后限制 8MB，留出 JSON/头部余量
            if encoded.len() > 12 * 1024 * 1024 {
                failed += 1;
                continue;
            }
            let bytes = match base64::engine::general_purpose::STANDARD.decode(encoded) {
                Ok(bytes) => bytes,
                Err(_) => {
                    failed += 1;
                    continue;
                }
            };
            if bytes.len() > 8 * 1024 * 1024 {
                failed += 1;
                continue;
            }
            let safe_name = sanitize_dropped_filename(name);
            // 每个文件放独立子目录，文件名保持原样（界面标签不会出现时间戳前缀）
            let drop_dir = dir.join(format!("{}_{}", stamp, index));
            if std::fs::create_dir_all(&drop_dir).is_err() {
                failed += 1;
                continue;
            }
            let target = drop_dir.join(&safe_name);
            match std::fs::write(&target, bytes) {
                Ok(_) => saved.push(target.to_string_lossy().into_owned()),
                Err(_) => failed += 1,
            }
        }
        if !saved.is_empty() {
            self.js_add_files(&saved);
            self.js_show_toast(&format!("已添加 {} 个文件", saved.len()), "success");
        }
        if failed > 0 {
            self.js_show_toast(
                &format!("{} 个文件添加失败；大文件请改用附件按钮选择", failed),
                "error",
            );
        }
        Ok(true)
    }

    /// 探测后端健康状态（不触发任务），结果回传前端头部状态胶囊。
    fn handle_check_backend(
        &mut self,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.health().await {
                    Ok(_) => sender.post(MainMessage::BackendStatus {
                        ok: true,
                        message: String::new(),
                    }),
                    Err(e) => sender.post(MainMessage::BackendStatus {
                        ok: false,
                        message: format!("{}", e),
                    }),
                }
            });
        });
        Ok(true)
    }

    /// 读取图表模板库等纯界面状态，回调 `window.app.loadUiState`。
    fn handle_load_ui_state(&mut self) -> std::result::Result<bool, Error> {
        let state = UiState::load();
        let payload = serde_json::json!({
            "chartTemplate": state.chart_template,
            "customTemplates": state.custom_chart_templates,
            "onboardingSeen": state.onboarding_seen,
            "uiTheme": state.ui_theme,
        });
        let json = serde_json::to_string(&payload).unwrap_or_else(|_| "{}".to_string());
        self.js(&format!(
            "window.app.loadUiState('{}')",
            Self::js_escape(&json)
        ));
        Ok(true)
    }

    /// 保存图表模板库；单独落盘，不触碰 settings.json 里的模型/数据库凭证。
    fn handle_save_ui_state(
        &mut self,
        data: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let chart_template = data
            .get("chartTemplate")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .chars()
            .take(200)
            .collect::<String>();
        let mut custom_templates = data
            .get("customTemplates")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        custom_templates.truncate(50);
        let onboarding_seen = data
            .get("onboardingSeen")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        let ui_theme = data
            .get("uiTheme")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .unwrap_or_default();
        // 只接受 system / light / dark，其它值回退跟随系统
        let ui_theme = match ui_theme.as_str() {
            "light" | "dark" => ui_theme,
            _ => String::new(),
        };
        let state = UiState {
            chart_template,
            custom_chart_templates: custom_templates,
            onboarding_seen,
            ui_theme,
        };
        if let Err(e) = state.save() {
            self.js_show_toast(&format!("保存模板库失败: {}", e), "error");
        }
        Ok(true)
    }

    // ===== 聊天 =====

    /// 清空聊天并开始新对话
    fn handle_new_chat(&mut self) -> std::result::Result<bool, Error> {
        self.conversation_id = None;
        self.js_clear_messages();
        Ok(true)
    }

    // ===== 历史记录 =====

    /// 从 API 加载对话列表
    fn handle_load_history(
        &mut self,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        // JS 初始化后首次请求，同步数据库配置和模型就绪状态到前端
        let configs = self.settings.db_configs.clone();
        self.js_set_db_configs(&configs);
        // 设置面板打开时才渲染模型列表，但首次引导要在启动时识别当前模型。
        let model_configs = self.settings.model_configs.clone();
        if !model_configs.is_empty() {
            self.js_set_model_configs(&model_configs);
        }
        self.notify_model_status();
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.list_conversations(20, 0).await {
                    Ok(resp) => {
                        sender.post(MainMessage::HistoryLoaded { conversations: resp.conversations, total: resp.total });
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast { message: format!("加载历史失败: {}", e), toast_type: "error".to_string() });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 用对话列表更新 UI
    pub(crate) fn handle_history_loaded(
        &mut self,
        convs: Vec<api::types::ConversationSummary>,
        total: usize,
    ) -> std::result::Result<bool, Error> {
        self.conversations = convs.clone();
        self.js_set_conversation_list(&convs, total);
        Ok(true)
    }

    /// 获取并显示对话详情
    fn handle_view_detail(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let conv_id = match data.get("conversationId").and_then(|v| v.as_str()) {
            Some(id) => id.to_string(),
            None => return Ok(false),
        };
        self.conversation_id = Some(conv_id.clone());
        self.js_set_status("正在获取对话详情…");
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.get_conversation(&conv_id).await {
                    Ok(detail) => {
                        sender.post(MainMessage::ConversationDetailLoaded(detail));
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast { message: format!("获取详情失败: {}", e), toast_type: "error".to_string() });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 删除选中的对话
    fn handle_delete_conversation(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let conv_id = match data.get("conversationId").and_then(|v| v.as_str()) {
            Some(id) => id.to_string(),
            None => return Ok(false),
        };
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.delete_conversation(&conv_id).await {
                    Ok(()) => {
                        sender.post(MainMessage::ConversationDeleted);
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast { message: format!("删除失败: {}", e), toast_type: "error".to_string() });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 删除最早的 N 个对话
    fn handle_delete_oldest(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let count = data.get("count").and_then(|v| v.as_u64()).unwrap_or(30) as u32;
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.delete_oldest(count).await {
                    Ok(resp) => {
                        let deleted = resp.get("deleted").and_then(|v| v.as_u64()).unwrap_or(0);
                        sender.post(MainMessage::ShowToast { message: format!("已删除最老 {} 个对话", deleted), toast_type: "success".to_string() });
                        sender.post(MainMessage::ConversationDeleted);
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast { message: format!("删除失败: {}", e), toast_type: "error".to_string() });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 批量删除选中的对话
    fn handle_batch_delete(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let ids: Vec<String> = data.get("ids")
            .and_then(|v| v.as_array())
            .map(|arr| arr.iter().filter_map(|x| x.as_str().map(String::from)).collect())
            .unwrap_or_default();
        if ids.is_empty() {
            self.js_show_toast("未选择对话", "error");
            return Ok(false);
        }
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.batch_delete(ids).await {
                    Ok(resp) => {
                        let deleted = resp.get("deleted").and_then(|v| v.as_u64()).unwrap_or(0);
                        sender.post(MainMessage::ShowToast { message: format!("已删除 {} 个对话", deleted), toast_type: "success".to_string() });
                        sender.post(MainMessage::ConversationDeleted);
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast { message: format!("删除失败: {}", e), toast_type: "error".to_string() });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 修改对话提示词
    fn handle_update_prompt(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let conv_id = match data.get("conversationId").and_then(|v| v.as_str()) {
            Some(id) => id.to_string(),
            None => return Ok(false),
        };
        let new_prompt = match data.get("prompt").and_then(|v| v.as_str()) {
            Some(p) => p.to_string(),
            None => return Ok(false),
        };
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.update_prompt(&conv_id, &new_prompt).await {
                    Ok(()) => {
                        sender.post(MainMessage::ShowToast {
                            message: "提示词已更新".to_string(),
                            toast_type: "success".to_string(),
                        });
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast {
                            message: format!("更新失败: {}", e),
                            toast_type: "error".to_string(),
                        });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 删除后刷新列表
    pub(crate) fn handle_conversation_deleted(
        &mut self,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        self.js_show_toast("对话已删除", "success");
        self.handle_load_history(sender)
    }

    /// 在聊天中还原对话详情
    pub(crate) fn handle_conversation_detail_loaded(
        &mut self,
        detail: api::types::ConversationDetail,
    ) -> std::result::Result<bool, Error> {
        let charts = detail.charts.clone().unwrap_or_default();
        let html_files = detail.html_file_paths.clone().unwrap_or_default();
        let codes = detail.codes.clone().unwrap_or_default();
        let context_cards = detail.context_cards.clone().unwrap_or_default();
        let chart_items: Vec<serde_json::Value> = html_files
            .iter()
            .enumerate()
            .map(|(i, hf)| {
                let ct = charts.get(i).cloned().unwrap_or_else(|| "?".to_string());
                let filename = filename_from_path(hf);
                serde_json::json!({
                    "chartType": ct,
                    "path": self.client.chart_url(&filename),
                    "title": filename,
                    "status": "success",
                    "code": codes.get(i).cloned().unwrap_or_default(),
                })
            })
            .collect();
        self.conversation_id = Some(detail.conversation_id.clone());
        // 详情已还原，清掉头部"正在获取对话详情…"（D4：之前一直残留）
        self.js_set_status("");
        let json = serde_json::json!({
            "conversation_id": detail.conversation_id,
            "user_prompt": detail.user_prompt,
            "file_paths": detail.file_paths,
            "viz_mode": detail.viz_mode,
            "status": detail.status,
            "agent_logs": detail.agent_logs,
            "chart_items": chart_items,
            "context_cards": context_cards,
            "error": detail.error,
            "created_at": detail.created_at,
        });
        self.js_restore_conversation(&json.to_string());
        Ok(true)
    }

    // ===== 任务事件 =====

    /// 存储 task_id
    pub(crate) fn handle_task_started(&mut self, task_id: String) -> std::result::Result<bool, Error> {
        self.task_id = Some(task_id.clone());
        // 结构化传递 task_id 给 JS（取代正则解析日志订阅 trace）
        self.js(&format!(
            "window.app.subscribeTrace('{}')",
            Self::js_escape(&task_id)
        ));
        Ok(false)
    }

    /// 记录本次任务所属对话，资产面板据此加载
    pub(crate) fn handle_conversation_assigned(
        &mut self,
        conversation_id: String,
    ) -> std::result::Result<bool, Error> {
        self.conversation_id = Some(conversation_id.clone());
        self.js_set_current_conversation(&conversation_id);
        Ok(false)
    }

    /// 资产清单加载完成，交给前端渲染
    pub(crate) fn handle_conversation_assets_loaded(
        &mut self,
        assets: api::types::ConversationAssetsResponse,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&serde_json::json!({
            "conversationId": assets.conversation_id,
            "taskId": assets.task_id,
            "assets": assets.assets,
        }))
        .unwrap_or_else(|_| "{\"assets\":[]}".to_string());
        self.js_set_conversation_assets(&json);
        Ok(false)
    }

    /// 任务完成，在聊天中展示图表卡片
    pub(crate) fn handle_task_completed(
        &mut self,
        charts: Vec<String>,
        html_files: Vec<String>,
        codes: Vec<String>,
        context_cards: Vec<serde_json::Value>,
    ) -> std::result::Result<bool, Error> {
        // 防竞态:已取消则忽略过期的完成回调
        if !self.is_generating {
            return Ok(false);
        }
        self.is_generating = false;
        self.task_id = None;
        self.js_set_generating(false);

        let total = html_files.len();
        if total == 0 {
            self.js_complete_task(
                &serde_json::json!({
                    "type": "charts",
                    "items": [],
                    "contextCards": context_cards,
                    "conversationId": self.conversation_id.clone().unwrap_or_default(),
                })
                .to_string(),
            );
        } else {
            let items: Vec<serde_json::Value> = (0..total)
                .map(|i| {
                    let ct = charts.get(i).cloned().unwrap_or_else(|| "?".to_string());
                    let hf = &html_files[i];
                    // 后端返回的 html_file_paths 可能含目录前缀（如 charts/xxx/chart.html），
                    // 但 /api/chart/<chart_id> 路由不匹配含 / 的路径，需提取纯文件名
                    let filename = filename_from_path(hf);
                    serde_json::json!({
                        "chartType": ct,
                        "chartId": filename.clone(),
                        "path": self.client.chart_url(&filename),
                        "title": filename,
                        "status": "success",
                        "code": codes.get(i).cloned().unwrap_or_default(),
                    })
                })
                .collect();
            let chart_json = serde_json::json!({
                "type": "charts",
                "items": items,
                "contextCards": context_cards,
                "conversationId": self.conversation_id.clone().unwrap_or_default(),
            })
            .to_string();
            self.js_complete_task(&chart_json);
        }
        self.js_set_status("完成");
        Ok(true)
    }

    /// 任务失败
    pub(crate) fn handle_task_failed(&mut self, err: String) -> std::result::Result<bool, Error> {
        // 防竞态:已取消(或已完成)则忽略过期的失败回调
        if !self.is_generating {
            return Ok(false);
        }
        self.is_generating = false;
        self.task_id = None;
        self.js_set_generating(false);
        self.js_fail_task(&format!("任务失败: {}", err));
        self.js_set_status("失败");
        Ok(true)
    }

    /// 任务取消(WS 收到 cancelled 状态,或轮询检测到取消)
    pub(crate) fn handle_task_cancelled(&mut self) -> std::result::Result<bool, Error> {
        // 若已被 handle_cancel_task 处理(is_generating=false),忽略过期回调
        if !self.is_generating {
            return Ok(false);
        }
        self.is_generating = false;
        self.task_id = None;
        self.js_set_generating(false);
        self.js_cancel_task();
        self.js_set_status("已取消");
        Ok(true)
    }

    /// 追加日志
    pub(crate) fn handle_append_log(&mut self, msg: String) -> std::result::Result<bool, Error> {
        self.js_append_log(&msg);
        Ok(true)
    }

    /// 更新状态栏
    pub(crate) fn handle_set_status(&mut self, msg: String) -> std::result::Result<bool, Error> {
        self.js_set_status(&msg);
        Ok(true)
    }

    /// 后端连接状态更新（头部胶囊 + 设置页卡片）
    pub(crate) fn handle_backend_status(
        &mut self,
        ok: bool,
        message: String,
    ) -> std::result::Result<bool, Error> {
        self.js_set_backend_status(ok, &message);
        Ok(true)
    }

    /// 更新进度条
    pub(crate) fn handle_set_progress(
        &mut self,
        percent: f64,
        text: String,
    ) -> std::result::Result<bool, Error> {
        self.js_set_progress(percent, &text);
        Ok(true)
    }

    /// 显示 Toast 通知
    pub(crate) fn handle_show_toast(
        &mut self,
        message: String,
        toast_type: String,
    ) -> std::result::Result<bool, Error> {
        self.js_show_toast(&message, &toast_type);
        Ok(true)
    }

    // ===== 模式切换 =====

    /// 切换模式
    fn handle_switch_mode(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        let mode = data.get("mode").and_then(|v| v.as_str()).unwrap_or("chat");
        match mode {
            "code" => {
                self.app_mode = AppMode::CodeCompletion;
                self.js_set_mode("code");
            }
            _ => {
                self.app_mode = AppMode::Chat;
                self.js_set_mode("chat");
            }
        }
        Ok(true)
    }

    // ===== 代码补全 =====

    /// 提交代码补全请求
    fn handle_complete_code(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        if self.is_generating {
            return Ok(false);
        }
        let prompt = data
            .get("prompt")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let files: Vec<String> = data
            .get("files")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(String::from))
                    .collect()
            })
            .unwrap_or_default();

        if files.is_empty() {
            self.js_add_message("assistant", "请先选择 .py 文件。");
            return Ok(true);
        }
        if prompt.trim().is_empty() {
            self.js_add_message("assistant", "请输入补全需求。");
            return Ok(true);
        }

        self.files = files.clone();
        self.js_start_task_message("正在补全代码...");
        self.is_generating = true;
        self.js_set_generating(true);
        self.js_set_status("补全中...");

        let client = self.client.clone();
        let sender = sender.clone();
        let model_cfg = self.settings.active_model_config();
        let (model_url, model_type, model_api_key) = match &model_cfg {
            Some(m) => (Some(m.model_url.clone()), Some(m.model_type.clone()), Some(m.model_api_key.clone())),
            None => (None, None, None),
        };

        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                let request = api::types::CompleteVizCodeRequest {
                    code_file_paths: files,
                    user_prompt: prompt,
                    scientific_lib: None,
                    model_url,
                    model_type,
                    model_api_key,
                };
                match client.complete_viz_code(&request).await {
                    Ok(resp) => {
                        match resp.results.into_iter().next() {
                            Some(r) => {
                                let libs_str = if r.recommended_libs.is_empty() {
                                    String::new()
                                } else {
                                    format!("依赖库: {}\n", r.recommended_libs.join(", "))
                                };
                                let snippet = r
                                    .inserted_snippet
                                    .or_else(|| r.completed_code.clone())
                                    .unwrap_or_default();
                                let code_text = format!(
                                    "说明: {}\n{}代码:\n{}",
                                    r.explanation.unwrap_or_default(),
                                    libs_str,
                                    snippet
                                );
                                let result = serde_json::json!({
                                    "type": "code",
                                    "code": code_text,
                                })
                                .to_string();
                                sender.post(MainMessage::CodeCompleted(result));
                            }
                            None => {
                                sender.post(MainMessage::TaskFailed(
                                    "代码补全返回空结果".to_string(),
                                ));
                            }
                        }
                    }
                    Err(e) => {
                        sender.post(MainMessage::TaskFailed(format!("代码补全失败: {}", e)));
                    }
                }
            });
        });
        Ok(true)
    }

    /// 在聊天中显示补全结果
    pub(crate) fn handle_code_completed(&mut self, code: String) -> std::result::Result<bool, Error> {
        self.is_generating = false;
        self.js_set_generating(false);
        self.js_complete_code_task(&code);
        self.js_set_status("完成");
        Ok(true)
    }

    // ===== 设置 =====

    /// 显示/隐藏设置面板
    fn handle_toggle_settings(&mut self) -> std::result::Result<bool, Error> {
        if self.show_settings {
            self.show_settings = false;
            self.js_hide_settings();
        } else {
            self.show_settings = true;
            let s = self.settings.clone();
            self.js_show_settings(&s);
        }
        Ok(true)
    }

    /// 保存设置
    fn handle_save_settings(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        self.settings.backend_url = data
            .get("backend")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        self.settings.api_key = data
            .get("apiKey")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        self.settings.model_url = opt_string(
            data.get("modelUrl")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
        );
        self.settings.model_type = opt_string(
            data.get("modelType")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
        );
        self.settings.model_api_key = opt_string(
            data.get("modelKey")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
        );

        // 解析模型配置列表（前端卡片式编辑后整体回传）
        if let Some(arr) = data.get("modelConfigs").and_then(|v| v.as_array()) {
            let old_configs = std::mem::take(&mut self.settings.model_configs);
            let mut new_configs: Vec<api::types::ModelConfig> = Vec::new();
            let ts = chrono::Local::now().timestamp_millis();
            for (idx, item) in arr.iter().enumerate() {
                let name = item
                    .get("name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if name.trim().is_empty() {
                    continue;
                }
                let id = item
                    .get("id")
                    .and_then(|v| v.as_str())
                    .and_then(|id| old_configs.iter().find(|m| m.id == id).map(|m| m.id.clone()))
                    .unwrap_or_else(|| format!("model_{}_{}", ts, idx));
                new_configs.push(api::types::ModelConfig {
                    id,
                    name,
                    model_type: item
                        .get("modelType")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    model_url: item
                        .get("modelUrl")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    model_api_key: item
                        .get("modelApiKey")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    enabled: item
                        .get("enabled")
                        .and_then(|v| v.as_bool())
                        .unwrap_or(false),
                });
            }
            self.settings.model_configs = new_configs;
        }

        self.settings.mcp_prompt = opt_string(
            data.get("mcp")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
        );
        self.settings.skill_prompt = opt_string(
            data.get("skill")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
        );

        // 解析数据库配置列表（前端卡片式编辑后整体回传）
        if let Some(arr) = data.get("dbConfigs").and_then(|v| v.as_array()) {
            let old_configs = std::mem::take(&mut self.settings.db_configs);
            let mut new_configs: Vec<api::types::DbConfig> = Vec::new();
            let ts = chrono::Local::now().timestamp_millis();
            for (idx, item) in arr.iter().enumerate() {
                let name = item
                    .get("name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if name.trim().is_empty() {
                    continue;
                }
                let id = item
                    .get("id")
                    .and_then(|v| v.as_str())
                    .filter(|id| !id.trim().is_empty())
                    .map(String::from)
                    .or_else(|| {
                        old_configs
                            .iter()
                            .find(|d| d.name == name)
                            .map(|d| d.id.clone())
                    })
                    .unwrap_or_else(|| format!("db_{}_{}", ts, idx));
                new_configs.push(api::types::DbConfig {
                    id,
                    name,
                    db_type: item
                        .get("dbType")
                        .and_then(|v| v.as_str())
                        .unwrap_or("MySQL")
                        .to_string(),
                    host: item
                        .get("host")
                        .and_then(|v| v.as_str())
                        .unwrap_or("localhost")
                        .to_string(),
                    port: item
                        .get("port")
                        .and_then(|v| v.as_str())
                        .unwrap_or("3306")
                        .to_string(),
                    user: item
                        .get("user")
                        .and_then(|v| v.as_str())
                        .unwrap_or("root")
                        .to_string(),
                    password: item
                        .get("password")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    database: item
                        .get("database")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    tables: item
                        .get("tables")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    query: item
                        .get("query")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                });
            }
            self.settings.db_configs = new_configs;
            self.clear_missing_selected_db();
        }

        if let Err(e) = self.settings.save() {
            // 保存失败时不要关面板，否则提示词/服务连接的修改会直接丢失。
            self.js_show_toast(&format!("设置保存失败: {}", e), "error");
            return Ok(true);
        }
        self.js_show_toast("设置已保存", "success");
        let configs = self.settings.db_configs.clone();
        self.js_set_db_configs(&configs);
        self.backend_url = self.settings.backend_display();
        self.client = api::ApiClient::new(&self.settings.backend_url, &self.settings.api_key);
        self.show_settings = false;
        self.js_hide_settings();
        self.js_set_status("设置已更新");
        let backend_for_js = self.settings.backend_url.clone();
        self.js_set_backend(&backend_for_js);
        self.notify_model_status();
        Ok(true)
    }

    /// 把当前启用模型是否完整同步给欢迎页；未配置/缺字段时给出可操作提示。
    fn notify_model_status(&mut self) {
        let (ready, name, message) = match self.settings.active_model_config() {
            Some(model) => {
                let ready = !model.model_url.trim().is_empty()
                    && !model.model_type.trim().is_empty();
                let message = if ready {
                    String::new()
                } else {
                    format!(
                        "模型「{}」配置不完整，请补全 API URL 和模型名称",
                        model.name
                    )
                };
                (ready, model.name, message)
            }
            None => (
                false,
                String::new(),
                "还没有启用模型，生成图表前需要先配置模型".to_string(),
            ),
        };
        self.js_set_model_status(ready, &name, &message);
    }

    /// 数据库配置被删除后，清掉输入区里已失效的选中项，避免下一次任务引用不存在的连接。
    fn clear_missing_selected_db(&mut self) {
        let name = match self.selected_db.as_ref() {
            Some(db) => db.name.clone(),
            None => return,
        };
        if !self.settings.db_configs.iter().any(|db| db.name == name) {
            self.selected_db = None;
            self.js_set_selected_db("");
        }
    }

    // ===== 数据库配置 =====

    /// 同步数据库配置列表（新增/编辑/删除/批量删除后立即持久化，不关闭设置面板）
    fn handle_sync_db_configs(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        let Some(arr) = data.get("dbConfigs").and_then(|v| v.as_array()) else {
            return Ok(true);
        };
        let old_configs = self.settings.db_configs.clone();
        let mut new_configs: Vec<api::types::DbConfig> = Vec::new();
        let ts = chrono::Local::now().timestamp_millis();
        for (idx, item) in arr.iter().enumerate() {
            let name = item
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            if name.trim().is_empty() {
                continue;
            }
            let id = item
                .get("id")
                .and_then(|v| v.as_str())
                .filter(|id| !id.trim().is_empty())
                .map(String::from)
                .or_else(|| {
                    old_configs
                        .iter()
                        .find(|d| d.name == name)
                        .map(|d| d.id.clone())
                })
                .unwrap_or_else(|| format!("db_{}_{}", ts, idx));
            new_configs.push(api::types::DbConfig {
                id,
                name,
                db_type: item
                    .get("dbType")
                    .and_then(|v| v.as_str())
                    .unwrap_or("MySQL")
                    .to_string(),
                host: item
                    .get("host")
                    .and_then(|v| v.as_str())
                    .unwrap_or("localhost")
                    .to_string(),
                port: item
                    .get("port")
                    .and_then(|v| v.as_str())
                    .unwrap_or("3306")
                    .to_string(),
                user: item
                    .get("user")
                    .and_then(|v| v.as_str())
                    .unwrap_or("root")
                    .to_string(),
                password: item
                    .get("password")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                database: item
                    .get("database")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                tables: item
                    .get("tables")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                query: item
                    .get("query")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
            });
        }
        self.settings.db_configs = new_configs;
        self.clear_missing_selected_db();
        match self.settings.save() {
            Ok(()) => {
                let configs = self.settings.db_configs.clone();
                self.js_set_db_configs(&configs);
            }
            Err(e) => {
                self.js_show_toast(&format!("数据库配置保存失败: {}", e), "error");
            }
        }
        Ok(true)
    }

    /// 按名称选择数据库配置（由前端 DB 选择弹窗触发）
    fn handle_select_db(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        let name = match data.get("name").and_then(|v| v.as_str()) {
            Some(n) => n.to_string(),
            None => {
                self.js_show_toast("未选择数据库", "info");
                return Ok(true);
            }
        };
        match self.settings.db_configs.iter().find(|d| d.name == name).cloned() {
            Some(db) => {
                self.selected_db = Some(db);
                self.js_set_selected_db(&name);
                self.js_show_toast(&format!("已选择数据库: {}", name), "success");
            }
            None => {
                self.js_show_toast("未找到该数据库配置", "error");
            }
        }
        Ok(true)
    }

    /// 切换启用的模型（单选，立即持久化）
    /// 接收 JS 传来的 modelConfigs（含未保存的新增/编辑），同步到 self.settings，
    /// 避免用旧 self.settings 覆盖 JS state 中的新增模型。
    fn handle_enable_model(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        let index = data.get("index").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
        // 同步 JS state 的 modelConfigs（含未保存的新增/编辑）
        if let Some(arr) = data.get("modelConfigs").and_then(|v| v.as_array()) {
            let ts = chrono::Local::now().timestamp_millis();
            let mut new_configs: Vec<api::types::ModelConfig> = Vec::new();
            for (i, item) in arr.iter().enumerate() {
                let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                if name.trim().is_empty() {
                    continue;
                }
                let id = item
                    .get("id")
                    .and_then(|v| v.as_str())
                    .map(String::from)
                    .unwrap_or_else(|| format!("model_{}_{}", ts, i));
                new_configs.push(api::types::ModelConfig {
                    id,
                    name,
                    model_type: item.get("modelType").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    model_url: item.get("modelUrl").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    model_api_key: item.get("modelApiKey").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    enabled: item.get("enabled").and_then(|v| v.as_bool()).unwrap_or(false),
                });
            }
            self.settings.model_configs = new_configs;
        }
        if index >= self.settings.model_configs.len() {
            return Ok(false);
        }
        // 单选：仅 index 启用，其余关闭
        for (i, m) in self.settings.model_configs.iter_mut().enumerate() {
            m.enabled = (i == index);
        }
        match self.settings.save() {
            Ok(()) => {
                let configs = self.settings.model_configs.clone();
                self.js_set_model_configs(&configs);
                self.notify_model_status();
                self.js_show_toast("已切换模型", "success");
            }
            Err(e) => {
                self.js_show_toast(&format!("保存失败: {}", e), "error");
            }
        }
        Ok(true)
    }

    /// 同步模型配置（新增/编辑/删除后立即持久化，不关闭设置面板）
    fn handle_sync_model_configs(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        if let Some(arr) = data.get("modelConfigs").and_then(|v| v.as_array()) {
            let ts = chrono::Local::now().timestamp_millis();
            let mut new_configs: Vec<api::types::ModelConfig> = Vec::new();
            for (i, item) in arr.iter().enumerate() {
                let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                if name.trim().is_empty() {
                    continue;
                }
                let id = item
                    .get("id")
                    .and_then(|v| v.as_str())
                    .map(String::from)
                    .unwrap_or_else(|| format!("model_{}_{}", ts, i));
                new_configs.push(api::types::ModelConfig {
                    id,
                    name,
                    model_type: item.get("modelType").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    model_url: item.get("modelUrl").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    model_api_key: item.get("modelApiKey").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    enabled: item.get("enabled").and_then(|v| v.as_bool()).unwrap_or(false),
                });
            }
            self.settings.model_configs = new_configs;
            match self.settings.save() {
                Ok(()) => {
                    let configs = self.settings.model_configs.clone();
                    self.js_set_model_configs(&configs);
                    self.notify_model_status();
                }
                Err(e) => {
                    self.js_show_toast(&format!("保存失败: {}", e), "error");
                }
            }
        }
        Ok(true)
    }

    /// 测试数据库连接并列出表（设置面板里的「测试连接」，不需要先保存配置）
    fn handle_test_db_config(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let config = api::types::DbConfig {
            id: String::new(),
            name: data
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            db_type: data
                .get("dbType")
                .and_then(|v| v.as_str())
                .unwrap_or("MySQL")
                .to_string(),
            host: data
                .get("host")
                .and_then(|v| v.as_str())
                .unwrap_or("localhost")
                .to_string(),
            port: data
                .get("port")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            user: data
                .get("user")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            password: data
                .get("password")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            database: data
                .get("database")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string(),
            // 测试连接只看库结构，不读取表名/自定义 SQL
            tables: String::new(),
            query: String::new(),
        };
        let db_config = config.to_json_string();
        let client = self.client.clone();
        let sender = sender.clone();

        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.list_db_tables(&db_config).await {
                    Ok(result) => sender.post(MainMessage::DbTablesLoaded(result)),
                    Err(e) => sender.post(MainMessage::ShowToast {
                        message: format!("数据库连接失败: {}", e),
                        toast_type: "error".to_string(),
                    }),
                }
            });
        });
        Ok(true)
    }

    /// 把后端返回的表列表转给 JS 渲染（点击表名可填入「表名」输入框）
    pub(crate) fn handle_db_tables_loaded(
        &mut self,
        result: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&result).unwrap_or_else(|_| "{}".to_string());
        self.js_show_db_tables(&json);
        Ok(true)
    }

    // ===== 技能管理（用户自定义技能 + AI 润色） =====

    fn handle_list_skills(
        &mut self,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.list_skills().await {
                    Ok(result) => sender.post(MainMessage::SkillsLoaded(result)),
                    Err(e) => sender.post(MainMessage::ShowToast {
                        message: format!("加载技能失败: {}", e),
                        toast_type: "error".to_string(),
                    }),
                }
            });
        });
        Ok(true)
    }

    fn handle_load_skill(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let name = data
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.get_skill(&name).await {
                    Ok(result) => sender.post(MainMessage::SkillLoaded(result)),
                    Err(e) => sender.post(MainMessage::ShowToast {
                        message: format!("读取技能失败: {}", e),
                        toast_type: "error".to_string(),
                    }),
                }
            });
        });
        Ok(true)
    }

    fn handle_save_skill(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let name = data
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        let content = data
            .get("content")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        // 用户技能改名：先保存新名称，再删除旧目录；内置技能改名时 JS 不会传 previousName。
        let previous_name = data
            .get("previousName")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if name.is_empty() || content.trim().is_empty() {
            self.js_show_toast("技能名与内容不能为空", "error");
            return Ok(true);
        }
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.save_skill(&name, &content).await {
                    Ok(mut result) => {
                        if !previous_name.is_empty() && previous_name != name {
                            match client.delete_skill(&previous_name).await {
                                Ok(_) => {
                                    if let Some(obj) = result.as_object_mut() {
                                        obj.insert(
                                            "renamed_from".to_string(),
                                            serde_json::json!(previous_name),
                                        );
                                    }
                                }
                                Err(e) => {
                                    if let Some(obj) = result.as_object_mut() {
                                        obj.insert(
                                            "rename_error".to_string(),
                                            serde_json::json!(e.to_string()),
                                        );
                                    }
                                }
                            }
                        }
                        sender.post(MainMessage::SkillSaved(result))
                    }
                    Err(e) => sender.post(MainMessage::SkillOperationFailed {
                        action: "save".to_string(),
                        message: format!("保存失败: {}", e),
                    }),
                }
            });
        });
        Ok(true)
    }

    fn handle_delete_skill(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let name = data
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.delete_skill(&name).await {
                    Ok(result) => sender.post(MainMessage::SkillDeleted(result)),
                    Err(e) => sender.post(MainMessage::SkillOperationFailed {
                        action: "delete".to_string(),
                        message: format!("删除失败: {}", e),
                    }),
                }
            });
        });
        Ok(true)
    }

    /// 批量删除用户技能（内置技能由后端再次拒绝，前端只允许选用户技能）。
    fn handle_delete_skills(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let names: Vec<String> = data
            .get("names")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(str::trim))
                    .filter(|name| !name.is_empty())
                    .map(String::from)
                    .collect()
            })
            .unwrap_or_default();
        if names.is_empty() {
            self.js_show_toast("未选择要删除的技能", "info");
            return Ok(true);
        }
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                let batch_names = names.clone();
                let mut deleted_count = 0usize;
                let mut failed: Vec<serde_json::Value> = Vec::new();
                for name in names {
                    match client.delete_skill(&name).await {
                        Ok(_) => deleted_count += 1,
                        Err(e) => failed.push(serde_json::json!({
                            "name": name,
                            "error": e.to_string(),
                        })),
                    }
                }
                sender.post(MainMessage::SkillDeleted(serde_json::json!({
                    "batch": true,
                    "names": batch_names,
                    "deleted_count": deleted_count,
                    "failed": failed,
                })));
            });
        });
        Ok(true)
    }

    fn handle_polish_skill(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let prompt = data
            .get("prompt")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        let name = data
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if prompt.is_empty() {
            self.js_show_toast("请先写一句需求描述", "error");
            return Ok(true);
        }

        // 与图表生成共用同一套模型配置（设置里启用的模型）
        let model_cfg = self.settings.active_model_config();
        let (model_url, model_type, model_api_key) = match &model_cfg {
            Some(m) => (
                Some(m.model_url.clone()),
                Some(m.model_type.clone()),
                Some(m.model_api_key.clone()),
            ),
            None => (None, None, None),
        };

        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client
                    .polish_skill(
                        &prompt,
                        &name,
                        model_url.as_deref(),
                        model_api_key.as_deref(),
                        model_type.as_deref(),
                    )
                    .await
                {
                    Ok(result) => sender.post(MainMessage::SkillPolished(result)),
                    Err(e) => sender.post(MainMessage::SkillPolishFailed(format!(
                        "AI 润色失败: {}",
                        e
                    ))),
                }
            });
        });
        Ok(true)
    }

    pub(crate) fn handle_skills_loaded(
        &mut self,
        result: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&result).unwrap_or_else(|_| "{}".to_string());
        self.js_skills_loaded(&json);
        Ok(true)
    }

    pub(crate) fn handle_skill_loaded(
        &mut self,
        result: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&result).unwrap_or_else(|_| "{}".to_string());
        self.js_skill_loaded(&json);
        Ok(true)
    }

    pub(crate) fn handle_skill_saved(
        &mut self,
        result: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&result).unwrap_or_else(|_| "{}".to_string());
        self.js_skill_saved(&json);
        Ok(true)
    }

    pub(crate) fn handle_skill_deleted(
        &mut self,
        result: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&result).unwrap_or_else(|_| "{}".to_string());
        self.js_skill_deleted(&json);
        Ok(true)
    }

    pub(crate) fn handle_skill_polished(
        &mut self,
        result: serde_json::Value,
    ) -> std::result::Result<bool, Error> {
        let json = serde_json::to_string(&result).unwrap_or_else(|_| "{}".to_string());
        self.js_skill_polished(&json);
        Ok(true)
    }

    pub(crate) fn handle_skill_polish_failed(
        &mut self,
        message: String,
    ) -> std::result::Result<bool, Error> {
        self.js_skill_polish_failed(&message);
        self.js_show_toast(&message, "error");
        Ok(true)
    }

    pub(crate) fn handle_skill_operation_failed(
        &mut self,
        action: String,
        message: String,
    ) -> std::result::Result<bool, Error> {
        self.js_skill_operation_failed(&action, &message);
        Ok(true)
    }

    // ===== 图表查看 =====

    /// 打开图表（在浏览器和 WebView 查看器中）
    fn handle_open_chart(&mut self, data: serde_json::Value) -> std::result::Result<bool, Error> {
        if let Some(path) = data.get("path").and_then(|v| v.as_str()) {
            #[cfg(target_os = "windows")]
            {
                std::process::Command::new("cmd")
                    .args(["/C", "start", "", path])
                    .spawn()
                    .ok();
            }
            self.js_open_chart(path);
        }
        Ok(true)
    }

    /// 请求后端图表目录路径（异步），收到后打开文件管理器
    fn handle_open_charts_dir(
        &mut self,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.get_charts_dir().await {
                    Ok(dir) => {
                        sender.post(MainMessage::OpenChartsDir(dir));
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast {
                            message: format!("获取图表目录失败: {}", e),
                            toast_type: "error".to_string(),
                        });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 在文件管理器中打开图表目录
    pub(crate) fn handle_open_charts_dir_exec(
        &mut self,
        dir: String,
    ) -> std::result::Result<bool, Error> {
        #[cfg(target_os = "windows")]
        {
            std::process::Command::new("explorer")
                .arg(&dir)
                .spawn()
                .ok();
        }
        Ok(true)
    }

    /// 请求后端图表目录，定位到指定图表（explorer /select）
    fn handle_reveal_chart(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let chart_id = match data.get("chartId").and_then(|v| v.as_str()) {
            Some(id) => id.to_string(),
            None => return Ok(false),
        };
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.get_charts_dir().await {
                    Ok(dir) => {
                        let file_path = std::path::Path::new(&dir).join(&chart_id);
                        sender.post(MainMessage::RevealChart(
                            file_path.to_string_lossy().to_string(),
                        ));
                    }
                    Err(e) => {
                        sender.post(MainMessage::ShowToast {
                            message: format!("获取图表目录失败: {}", e),
                            toast_type: "error".to_string(),
                        });
                    }
                }
            });
        });
        Ok(true)
    }

    /// 在文件管理器中定位到指定图表文件（explorer /select）
    pub(crate) fn handle_reveal_chart_exec(
        &mut self,
        path: String,
    ) -> std::result::Result<bool, Error> {
        #[cfg(target_os = "windows")]
        {
            std::process::Command::new("explorer")
                .arg(format!("/select,{}", path))
                .spawn()
                .ok();
        }
        Ok(true)
    }

    /// 导出图表到用户选定的本地目录（后端不写用户路径，安全）
    async fn handle_export_chart(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let chart_id = match data.get("chartId").and_then(|v| v.as_str()) {
            Some(id) => id.to_string(),
            None => return Ok(false),
        };
        let dir = match FileBox::new()
            .title("选择导出目录")
            .open_folder(&self.window)?
            .await?
        {
            Some(d) => d,
            None => return Ok(false), // 用户取消
        };
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.download_chart(&chart_id).await {
                    Ok(bytes) => {
                        let out_path = dir.join(&chart_id);
                        match std::fs::write(&out_path, &bytes) {
                            Ok(()) => sender.post(MainMessage::ShowToast {
                                message: format!("已导出: {}", out_path.display()),
                                toast_type: "success".to_string(),
                            }),
                            Err(e) => sender.post(MainMessage::ShowToast {
                                message: format!("写入失败: {}", e),
                                toast_type: "error".to_string(),
                            }),
                        }
                    }
                    Err(e) => sender.post(MainMessage::ShowToast {
                        message: format!("下载失败: {}", e),
                        toast_type: "error".to_string(),
                    }),
                }
            });
        });
        Ok(true)
    }

    /// 批量导出当前对话中选中的图表版本：只选一次目录，逐个下载到本地
    async fn handle_export_charts(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let chart_ids: Vec<String> = data
            .get("chartIds")
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .filter_map(|item| item.as_str())
                    .filter(|id| !id.is_empty())
                    .take(200)
                    .map(String::from)
                    .collect()
            })
            .unwrap_or_default();
        if chart_ids.is_empty() {
            return Ok(false);
        }
        let dir = match FileBox::new()
            .title("选择批量导出目录")
            .open_folder(&self.window)?
            .await?
        {
            Some(d) => d,
            None => return Ok(false), // 用户取消
        };
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                let mut exported = 0usize;
                let mut failed = 0usize;
                for chart_id in chart_ids {
                    let file_name = std::path::Path::new(&chart_id)
                        .file_name()
                        .map(|name| name.to_os_string())
                        .unwrap_or_else(|| std::ffi::OsString::from("chart.html"));
                    match client.download_chart(&chart_id).await {
                        Ok(bytes) => match std::fs::write(dir.join(&file_name), &bytes) {
                            Ok(()) => exported += 1,
                            Err(_) => failed += 1,
                        },
                        Err(_) => failed += 1,
                    }
                }
                if failed == 0 {
                    sender.post(MainMessage::ShowToast {
                        message: format!("已导出 {} 个图表: {}", exported, dir.display()),
                        toast_type: "success".to_string(),
                    });
                } else if exported == 0 {
                    sender.post(MainMessage::ShowToast {
                        message: format!("批量导出失败，{} 个图表都未写入", failed),
                        toast_type: "error".to_string(),
                    });
                } else {
                    sender.post(MainMessage::ShowToast {
                        message: format!(
                            "已导出 {} 个，失败 {} 个: {}",
                            exported,
                            failed,
                            dir.display()
                        ),
                        toast_type: "warning".to_string(),
                    });
                }
            });
        });
        Ok(true)
    }

    /// 保存 JS 收集的图表 PNG（批次 3）：选一次目录，解码 dataURL 逐张落盘。
    async fn handle_save_export_images(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        let items: Vec<(String, Vec<u8>)> = data
            .get("files")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|item| {
                        let name = item.get("name")?.as_str()?.to_string();
                        let url = item.get("dataUrl")?.as_str()?;
                        let encoded = url.strip_prefix("data:image/png;base64,")?;
                        if encoded.len() > 10 * 1024 * 1024 {
                            return None; // 单张超过 10MB，跳过
                        }
                        let bytes = base64::engine::general_purpose::STANDARD
                            .decode(encoded)
                            .ok()?;
                        Some((name, bytes))
                    })
                    .collect()
            })
            .unwrap_or_default();
        if items.is_empty() {
            self.js_show_toast("没有可保存的图片", "error");
            return Ok(true);
        }
        let dir = match FileBox::new()
            .title("选择图片保存目录")
            .open_folder(&self.window)?
            .await?
        {
            Some(d) => d,
            None => return Ok(false),
        };
        let mut saved = 0usize;
        let mut used: std::collections::HashSet<String> = std::collections::HashSet::new();
        for (name, bytes) in &items {
            let mut stem: String = name
                .chars()
                .map(|c| {
                    if c.is_alphanumeric() || "（）()·-_ ".contains(c) {
                        c
                    } else {
                        '_'
                    }
                })
                .collect();
            if stem.trim().is_empty() {
                stem = "chart".to_string();
            }
            let mut target = dir.join(format!("{}.png", stem));
            let mut n = 1;
            while target.exists() || !used.insert(target.display().to_string()) {
                target = dir.join(format!("{}_{}.png", stem, n));
                n += 1;
            }
            if std::fs::write(&target, bytes).is_ok() {
                saved += 1;
            }
        }
        self.js_show_toast(
            &format!("已导出 {} 张图片: {}", saved, dir.display()),
            if saved == items.len() { "success" } else { "warning" },
        );
        Ok(true)
    }

    /// 生成图表报告 DOCX（批次 3）：把 JS 收集的图片与元数据交给后端组装后落盘。
    async fn handle_export_report(
        &mut self,
        data: serde_json::Value,
        sender: &ComponentSender<MainModel>,
    ) -> std::result::Result<bool, Error> {
        if !data.is_object() {
            return Ok(false);
        }
        let dir = match FileBox::new()
            .title("选择报告保存目录")
            .open_folder(&self.window)?
            .await?
        {
            Some(d) => d,
            None => return Ok(false), // 用户取消
        };
        let title = data
            .get("title")
            .and_then(|v| v.as_str())
            .unwrap_or("数据图表报告")
            .to_string();
        let client = self.client.clone();
        let sender = sender.clone();
        std::thread::spawn(move || {
            let handle = tokio_handle();
            handle.block_on(async move {
                match client.export_report_docx(&data).await {
                    Ok(bytes) => {
                        let stem: String = title
                            .chars()
                            .map(|c| {
                                if c.is_alphanumeric() || "（）()·-_ ".contains(c) {
                                    c
                                } else {
                                    '_'
                                }
                            })
                            .collect();
                        let mut target = dir.join(format!("{}.docx", stem));
                        let mut n = 1;
                        while target.exists() {
                            target = dir.join(format!("{}_{}.docx", stem, n));
                            n += 1;
                        }
                        match std::fs::write(&target, &bytes) {
                            Ok(()) => sender.post(MainMessage::ShowToast {
                                message: format!("报告已生成: {}", target.display()),
                                toast_type: "success".to_string(),
                            }),
                            Err(e) => sender.post(MainMessage::ShowToast {
                                message: format!("报告写入失败: {}", e),
                                toast_type: "error".to_string(),
                            }),
                        }
                    }
                    Err(e) => sender.post(MainMessage::ShowToast {
                        message: format!("报告生成失败: {}", e),
                        toast_type: "error".to_string(),
                    }),
                }
            });
        });
        Ok(true)
    }
}

/// 拖拽文件名清洗：只保留单层文件名，去掉路径分隔符/控制字符，限制长度。
/// 调用方会把文件放进时间戳子目录，避免 Windows 保留名（CON/NUL…）冲突。
fn sanitize_dropped_filename(name: &str) -> String {
    let base = std::path::Path::new(name)
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("dropped_file");
    let cleaned: String = base
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || matches!(c, '.' | '_' | '-' | ' ' | '(' | ')' | '[' | ']') {
                c
            } else {
                '_'
            }
        })
        .collect();
    let trimmed = cleaned.trim_matches(|c| c == '.' || c == ' ');
    let limited: String = trimmed.chars().take(120).collect();
    if limited.is_empty() {
        "dropped_file".to_string()
    } else {
        limited
    }
}
