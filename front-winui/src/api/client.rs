/// HTTP 客户端封装
///
/// 封装 reqwest，提供与 DataVisualServer 后端交互的方法。
/// 所有方法都是 async，需在 tokio 运行时中调用。
/// 错误处理：根据 HTTP 状态码返回分级错误信息。

use std::path::Path;
use std::time::Duration;

use anyhow::{Context, Result};
use reqwest::{Client, StatusCode};

use super::types::*;

/// 后端 API 客户端
#[derive(Clone)]
pub struct ApiClient {
    client: Client,
    base_url: String,
    api_key: String,
}

/// 根据 HTTP 状态码和响应体生成分级错误信息
///
/// - 400: 参数错误（显示后端 detail）
/// - 401: 认证失败（提示检查 API Key）
/// - 404: 资源不存在
/// - 500: 服务器错误
fn format_http_error(status: StatusCode, body: &str) -> String {
    // 尝试从响应体中解析 ErrorResponse
    let detail = serde_json::from_str::<ErrorResponse>(body)
        .map(|e| e.detail)
        .unwrap_or_else(|_| body.to_string());

    match status {
        StatusCode::BAD_REQUEST => format!("参数错误: {}", detail),
        StatusCode::UNAUTHORIZED => format!("认证失败（请检查 API Key）: {}", detail),
        StatusCode::NOT_FOUND => format!("资源不存在: {}", detail),
        StatusCode::BAD_GATEWAY => format!("连接失败: {}", detail),
        StatusCode::INTERNAL_SERVER_ERROR => format!("服务器错误: {}", detail),
        _ => format!("后端返回错误 {}: {}", status, detail),
    }
}

/// 把本地文件流式附加到 multipart 表单（图表提交与数据预览共用）。
async fn attach_files(
    mut form: reqwest::multipart::Form,
    file_paths: &[String],
) -> Result<reqwest::multipart::Form> {
    for file_path in file_paths {
        let path = Path::new(file_path);
        if !path.exists() {
            anyhow::bail!("文件不存在: {}", file_path);
        }
        let filename = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("file");

        // 流式读取文件，避免大文件全部读入内存
        let file = tokio::fs::File::open(file_path)
            .await
            .context(format!("读取文件失败: {}", file_path))?;
        let size = file.metadata().await.map(|m| m.len()).unwrap_or(0);
        let stream = tokio_util::io::ReaderStream::new(file);
        let body = reqwest::Body::wrap_stream(stream);
        let part = reqwest::multipart::Part::stream_with_length(body, size)
            .file_name(filename.to_string());
        form = form.part("files", part);
    }
    Ok(form)
}

impl ApiClient {
    /// 创建新的 API 客户端
    pub fn new(base_url: &str, api_key: &str) -> Self {
        let client = Client::builder()
            .timeout(Duration::from_secs(300))
            .connect_timeout(Duration::from_secs(10))
            .build()
            .expect("Failed to create HTTP client");

        Self {
            client,
            base_url: base_url.trim_end_matches('/').to_string(),
            api_key: api_key.to_string(),
        }
    }

    /// 轻量健康检查：前端启动和保存设置后探测后端是否可用。
    ///
    /// 只请求 `/api/health`，不触发任务、不读取数据；失败时把分级错误信息
    /// 返回给界面，提示用户检查服务地址或 API Key。
    pub async fn health(&self) -> Result<()> {
        let url = format!("{}/api/health", self.base_url);
        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .with_context(|| format!("连接后端失败: {}", self.base_url))?;
        if resp.status().is_success() {
            return Ok(());
        }
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        anyhow::bail!("{}", format_http_error(status, &body))
    }

    /// 提交图表生成任务
    ///
    /// 成功返回 GenerateChartResponse（含 task_id）。
    /// 错误返回分级信息：
    /// - 400: 参数错误（如缺少 files/db_config）
    /// - 401: API Key 无效
    /// - 500: 服务器内部错误
    pub async fn generate_chart(
        &self,
        request: &GenerateChartRequest,
    ) -> Result<GenerateChartResponse> {
        let url = format!("{}/api/generate-chart-with-prompt", self.base_url);

        let mut form = reqwest::multipart::Form::new()
            .text("user_prompt", request.user_prompt.clone())
            .text("viz_mode", request.viz_mode.as_str().to_string());

        if let Some(db_config) = &request.db_config {
            form = form.text("db_config", db_config.clone());
        }
        if let Some(api_config) = &request.api_config {
            form = form.text("api_config", api_config.clone());
        }
        if let Some(config) = &request.config {
            form = form.text("config", config.clone());
        }
        if let Some(model_url) = &request.model_url {
            form = form.text("model_url", model_url.clone());
        }
        if let Some(model_type) = &request.model_type {
            form = form.text("model_type", model_type.clone());
        }
        if let Some(model_api_key) = &request.model_api_key {
            form = form.text("model_api_key", model_api_key.clone());
        }
        if let Some(mcp_prompt) = &request.mcp_prompt {
            form = form.text("mcp_prompt", mcp_prompt.clone());
        }
        if let Some(skill_prompt) = &request.skill_prompt {
            form = form.text("skill_prompt", skill_prompt.clone());
        }
        // 只在开启时下发：未设置时后端仍可回落到 VISION_MULTI_TABLE 环境变量
        if request.multi_table {
            form = form.text("multi_table", "1");
        }

        let form = attach_files(form, &request.file_paths).await?;
        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .multipart(form)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status == StatusCode::ACCEPTED || status == StatusCode::OK {
            serde_json::from_str::<GenerateChartResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 编辑代码重渲染：按用户修改后的生成代码重新执行（无 LLM）。
    pub async fn rerun_chart_code(&self, chart_id: &str, code: &str) -> Result<GenerateChartResponse> {
        let url = format!("{}/api/rerun-chart-code", self.base_url);

        let form = reqwest::multipart::Form::new()
            .text("chart_id", chart_id.to_string())
            .text("code", code.to_string());

        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .multipart(form)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status == StatusCode::ACCEPTED || status == StatusCode::OK {
            serde_json::from_str::<GenerateChartResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 单图二次优化：对已生成的图表按新指令重渲染（不重跑数据接入与规划）。
    pub async fn optimize_chart(
        &self,
        request: &OptimizeChartRequest,
    ) -> Result<GenerateChartResponse> {
        let url = format!("{}/api/optimize-chart", self.base_url);

        let mut form = reqwest::multipart::Form::new()
            .text("chart_id", request.chart_id.clone())
            .text("user_prompt", request.user_prompt.clone());

        if let Some(config) = &request.config {
            form = form.text("config", config.clone());
        }
        if let Some(model_url) = &request.model_url {
            form = form.text("model_url", model_url.clone());
        }
        if let Some(model_type) = &request.model_type {
            form = form.text("model_type", model_type.clone());
        }
        if let Some(model_api_key) = &request.model_api_key {
            form = form.text("model_api_key", model_api_key.clone());
        }

        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .multipart(form)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status == StatusCode::ACCEPTED || status == StatusCode::OK {
            serde_json::from_str::<GenerateChartResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 上传文件并获取数据预览（同步等待解析完成）。
    ///
    /// 图片 / PDF 会调用视觉模型抽表，耗时可能较长，因此单独放宽请求超时。
    pub async fn data_profile(
        &self,
        file_paths: &[String],
        hint: &str,
        multi_table: bool,
        db_config: Option<&str>,
        api_config: Option<&str>,
        model_url: Option<&str>,
        model_api_key: Option<&str>,
    ) -> Result<serde_json::Value> {
        let url = format!("{}/api/data-profile", self.base_url);

        let mut form = reqwest::multipart::Form::new();
        if !hint.trim().is_empty() {
            form = form.text("hint", hint.trim().to_string());
        }
        if multi_table {
            form = form.text("multi_table", "1");
        }
        if let Some(db_config) = db_config {
            form = form.text("db_config", db_config.to_string());
        }
        if let Some(api_config) = api_config {
            form = form.text("api_config", api_config.to_string());
        }
        if let Some(model_url) = model_url {
            form = form.text("model_url", model_url.to_string());
        }
        if let Some(model_api_key) = model_api_key {
            form = form.text("model_api_key", model_api_key.to_string());
        }
        let form = attach_files(form, file_paths).await?;

        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .timeout(Duration::from_secs(900))
            .multipart(form)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status == StatusCode::OK {
            serde_json::from_str::<serde_json::Value>(&body)
                .context(format!("解析数据预览响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 测试数据库连接并列出表（设置面板「测试连接」）。
    ///
    /// `db_config` 是 `DbConfig::to_json_string()` 生成的 JSON。后端建连超时 5 秒，
    /// 这里再留一点余量，避免网络异常时把界面卡住。
    pub async fn list_db_tables(&self, db_config: &str) -> Result<serde_json::Value> {
        let url = format!("{}/api/data-source/db-tables", self.base_url);

        let form = reqwest::multipart::Form::new().text("db_config", db_config.to_string());
        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .timeout(Duration::from_secs(20))
            .multipart(form)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&body)
                .context(format!("解析数据库表列表失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 技能索引（内置 + 用户）
    pub async fn list_skills(&self) -> Result<serde_json::Value> {
        let url = format!("{}/api/skills", self.base_url);
        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .timeout(Duration::from_secs(20))
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&body)
                .context(format!("解析技能列表失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 读取单个技能全文
    pub async fn get_skill(&self, name: &str) -> Result<serde_json::Value> {
        let url = format!("{}/api/skills/{}", self.base_url, name);
        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .timeout(Duration::from_secs(20))
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&body)
                .context(format!("解析技能内容失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 保存 / 更新用户技能（后端会校验 frontmatter 与名称）
    pub async fn save_skill(&self, name: &str, content: &str) -> Result<serde_json::Value> {
        let url = format!("{}/api/skills/{}", self.base_url, name);
        let body = serde_json::json!({ "content": content });
        let resp = self
            .client
            .put(&url)
            .header("X-API-Key", &self.api_key)
            .json(&body)
            .timeout(Duration::from_secs(30))
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;
        let status = resp.status();
        let text = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&text)
                .context(format!("解析保存结果失败: {}", text))
        } else {
            anyhow::bail!(format_http_error(status, &text))
        }
    }

    /// 删除用户技能
    pub async fn delete_skill(&self, name: &str) -> Result<serde_json::Value> {
        let url = format!("{}/api/skills/{}", self.base_url, name);
        let resp = self
            .client
            .delete(&url)
            .header("X-API-Key", &self.api_key)
            .timeout(Duration::from_secs(20))
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;
        let status = resp.status();
        let text = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&text)
                .context(format!("解析删除结果失败: {}", text))
        } else {
            anyhow::bail!(format_http_error(status, &text))
        }
    }

    /// AI 润色：一句话需求 → SKILL.md 草稿（不保存）
    pub async fn polish_skill(
        &self,
        prompt: &str,
        name: &str,
        model_url: Option<&str>,
        model_api_key: Option<&str>,
        model_type: Option<&str>,
    ) -> Result<serde_json::Value> {
        let url = format!("{}/api/skills/polish", self.base_url);
        let body = serde_json::json!({
            "prompt": prompt,
            "name": name,
            "model_url": model_url.unwrap_or(""),
            "model_api_key": model_api_key.unwrap_or(""),
            "model_type": model_type.unwrap_or(""),
        });
        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .json(&body)
            .timeout(Duration::from_secs(180))
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;
        let status = resp.status();
        let text = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&text)
                .context(format!("解析润色结果失败: {}", text))
        } else {
            anyhow::bail!(format_http_error(status, &text))
        }
    }

    /// 下载数据预览导出（CSV / ZIP）。
    ///
    /// `path` 必须是后端数据导出相对路径（预览 CSV 或图表明细 CSV），
    /// 避免前端用任意 URL 拉取。
    pub async fn download_export(&self, path: &str) -> Result<Vec<u8>> {
        if !path.starts_with("/api/data-profile/export")
            && !path.starts_with("/api/chart-data/")
            && !path.starts_with("/api/chart-bundle/")
        {
            anyhow::bail!("不支持的导出地址");
        }
        let url = format!("{}{}", self.base_url, path);
        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        if !status.is_success() {
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!(format_http_error(status, &body));
        }
        Ok(resp
            .bytes()
            .await
            .context("读取导出内容失败")?
            .to_vec())
    }

    /// 图表报告组装（批次 3）：把前端收集的图片与元数据交给后端生成 DOCX。
    pub async fn export_report_docx(&self, body: &serde_json::Value) -> Result<Vec<u8>> {
        let url = format!("{}/api/export/docx", self.base_url);
        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .json(body)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        if !status.is_success() {
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!(format_http_error(status, &body));
        }
        Ok(resp
            .bytes()
            .await
            .context("读取报告内容失败")?
            .to_vec())
    }

    /// 查询任务状态
    ///
    /// 错误返回分级信息：
    /// - 401: API Key 无效
    /// - 404: 任务不存在
    /// - 500: 服务器内部错误
    pub async fn get_task(&self, task_id: &str) -> Result<TaskResponse> {
        let url = format!("{}/api/task/{}", self.base_url, task_id);

        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status == StatusCode::OK {
            serde_json::from_str::<TaskResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 轮询任务直到完成（或超时）
    ///
    /// 每秒轮询一次，最多等待 5 分钟。
    /// 每 5 秒调用 on_progress 回调（传入已等待秒数）。
    /// 成功返回 TaskResponse（含 result）。
    /// 失败返回任务错误信息或超时。
    pub async fn poll_task_until_done<F>(
        &self,
        task_id: &str,
        on_progress: F,
    ) -> Result<TaskResponse>
    where
        F: Fn(u64),
    {
        let max_attempts = 300; // 5 分钟
        let mut consecutive_errors = 0;
        for i in 0..max_attempts {
            let task = match self.get_task(task_id).await {
                Ok(task) => task,
                Err(e) => {
                    consecutive_errors += 1;
                    // 连续 3 次错误（含 404 任务不存在）直接放弃
                    if consecutive_errors >= 3 {
                        anyhow::bail!("查询任务失败（连续 {} 次）: {}", consecutive_errors, e);
                    }
                    if i % 5 == 0 {
                        tracing::warn!("查询任务失败，继续重试: {}", e);
                    }
                    tokio::time::sleep(Duration::from_secs(1)).await;
                    continue;
                }
            };
            consecutive_errors = 0;
            match task.status {
                TaskStatus::Success => return Ok(task),
                TaskStatus::Failed => {
                    anyhow::bail!("任务失败: {}", task.error.unwrap_or_default())
                }
                TaskStatus::Cancelled => {
                    anyhow::bail!("任务已取消")
                }
                _ => {
                    if i % 5 == 0 && i > 0 {
                        on_progress(i);
                    }
                    tokio::time::sleep(Duration::from_secs(1)).await;
                }
            }
        }
        anyhow::bail!("任务超时（5 分钟）")
    }

    /// 获取图表 HTML 的 URL
    ///
    /// 返回可直接在浏览器/WebView2 中加载的 URL。
    pub fn chart_url(&self, chart_id: &str) -> String {
        format!("{}/api/chart/{}", self.base_url, chart_id)
    }

    /// 获取后端固定图表目录的绝对路径
    pub async fn get_charts_dir(&self) -> Result<String> {
        let url = format!("{}/api/charts-dir", self.base_url);
        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&body)
                .ok()
                .and_then(|v| v.get("dir").and_then(|d| d.as_str()).map(String::from))
                .ok_or_else(|| anyhow::anyhow!("解析 charts-dir 响应失败"))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 下载图表 HTML 字节（用于导出到用户本地，后端不写用户路径）
    pub async fn download_chart(&self, chart_id: &str) -> Result<Vec<u8>> {
        let url = self.chart_url(chart_id);
        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;
        let status = resp.status();
        if status.is_success() {
            Ok(resp.bytes().await?.to_vec())
        } else {
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 提交代码可视化补全
    ///
    /// 错误返回分级信息：
    /// - 400: code_file_paths 为空
    /// - 401: API Key 无效
    /// - 500: 服务器内部错误
    pub async fn complete_viz_code(
        &self,
        request: &CompleteVizCodeRequest,
    ) -> Result<CompleteVizCodeResponse> {
        let url = format!("{}/api/complete-viz-code", self.base_url);

        let resp = self
            .client
            .post(&url)
            .header("X-API-Key", &self.api_key)
            .json(request)
            .send()
            .await
            .context("网络请求失败（后端是否已启动？）")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status.is_success() {
            serde_json::from_str::<CompleteVizCodeResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    // ============================================================
    // 对话日志 CRUD
    // ============================================================

    /// 列出对话（分页）
    pub async fn list_conversations(&self, limit: u32, offset: u32) -> Result<ConversationListResponse> {
        let url = format!("{}/api/conversations?limit={}&offset={}", self.base_url, limit, offset);

        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status.is_success() {
            serde_json::from_str::<ConversationListResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 获取对话详情
    pub async fn get_conversation(&self, conversation_id: &str) -> Result<ConversationDetail> {
        let url = format!("{}/api/conversations/{}", self.base_url, conversation_id);

        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status.is_success() {
            serde_json::from_str::<ConversationDetail>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 获取当前对话的图表资产（含优化版本链）
    pub async fn get_conversation_assets(
        &self,
        conversation_id: &str,
    ) -> Result<ConversationAssetsResponse> {
        let url = format!(
            "{}/api/conversation-assets/{}",
            self.base_url, conversation_id
        );

        let resp = self
            .client
            .get(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;

        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();

        if status.is_success() {
            serde_json::from_str::<ConversationAssetsResponse>(&body)
                .context(format!("解析响应失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 删除对话
    pub async fn delete_conversation(&self, conversation_id: &str) -> Result<()> {
        let url = format!("{}/api/conversations/{}", self.base_url, conversation_id);

        let resp = self
            .client
            .delete(&url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;

        let status = resp.status();
        if !status.is_success() {
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!(format_http_error(status, &body))
        }
        Ok(())
    }

    /// 删除最早的 N 个对话
    pub async fn delete_oldest(&self, count: u32) -> Result<serde_json::Value> {
        let url = format!("{}/api/conversations/oldest?count={}", self.base_url, count);
        let resp = self.client.delete(&url)
            .header("X-API-Key", &self.api_key)
            .send().await.context("网络请求失败")?;
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&body).context(format!("解析失败: {}", body))
        } else {
            anyhow::bail!(format_http_error(status, &body))
        }
    }

    /// 批量删除对话
    pub async fn batch_delete(&self, ids: Vec<String>) -> Result<serde_json::Value> {
        let url = format!("{}/api/conversations/batch", self.base_url);
        let body = serde_json::json!({ "ids": ids }).to_string();
        let resp = self.client.delete(&url)
            .header("X-API-Key", &self.api_key)
            .header("Content-Type", "application/json")
            .body(body)
            .send().await.context("网络请求失败")?;
        let status = resp.status();
        let resp_body = resp.text().await.unwrap_or_default();
        if status.is_success() {
            serde_json::from_str::<serde_json::Value>(&resp_body).context(format!("解析失败: {}", resp_body))
        } else {
            anyhow::bail!(format_http_error(status, &resp_body))
        }
    }

    /// 修改提示词
    pub async fn update_prompt(&self, conversation_id: &str, new_prompt: &str) -> Result<()> {
        let url = format!("{}/api/conversations/{}/prompt", self.base_url, conversation_id);

        let body = serde_json::json!({"user_prompt": new_prompt});
        let resp = self
            .client
            .put(&url)
            .header("X-API-Key", &self.api_key)
            .json(&body)
            .send()
            .await
            .context("网络请求失败")?;

        let status = resp.status();
        if !status.is_success() {
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!(format_http_error(status, &body))
        }
        Ok(())
    }

    /// 构建 WebSocket URL
    pub fn ws_task_url(&self, task_id: &str) -> String {
        let ws_base = self.base_url.replace("http://", "ws://").replace("https://", "wss://");
        format!("{}/ws/task/{}", ws_base, task_id)
    }

    /// 获取 base_url（公开方法）
    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    /// 获取 api_key（公开方法，供 WebSocket 等需要自行构造请求头的场景使用）
    pub fn api_key(&self) -> &str {
        &self.api_key
    }

    /// 发送简单的 POST 请求（无 body）
    pub async fn raw_post(&self, url: &str) -> Result<()> {
        let resp = self
            .client
            .post(url)
            .header("X-API-Key", &self.api_key)
            .send()
            .await
            .context("网络请求失败")?;

        let status = resp.status();
        if !status.is_success() {
            let body = resp.text().await.unwrap_or_default();
            anyhow::bail!(format_http_error(status, &body))
        }
        Ok(())
    }
}
