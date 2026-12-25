export function errorMessage(error: unknown) {
  if (!(error instanceof Error)) return '操作失败'
  try {
    const { detail } = JSON.parse(error.message)
    return typeof detail === 'string' ? detail : '请求参数有误'
  } catch {
    return error.message
  }
}
