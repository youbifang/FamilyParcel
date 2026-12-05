import assert from 'node:assert/strict'
import test from 'node:test'
import { fuzzyMatch } from '../src/fuzzy.ts'

test('包含匹配：输入关键字即可命中存放点中间片段', () => {
  assert.equal(fuzzyMatch('弘扬', '弘扬小区菜鸟驿站'), true)
  assert.equal(fuzzyMatch('弘扬', '菜鸟驿站（弘扬店）'), true)
})

test('空格与标点归一化', () => {
  assert.equal(fuzzyMatch('弘 扬', '菜鸟驿站-弘 扬小区店'), true)
  assert.equal(fuzzyMatch('5-2-301', '5 2 301'), true)
  assert.equal(fuzzyMatch('ｊｄ１２３', 'JD123'), true)
})

test('多关键词任意顺序命中', () => {
  assert.equal(fuzzyMatch('弘扬 菜鸟', '菜鸟驿站(弘扬店)'), true)
})

test('非连续字符顺序命中', () => {
  assert.equal(fuzzyMatch('弘菜', '弘扬小区菜鸟驿站'), true)
})

test('不相关的关键词不命中', () => {
  assert.equal(fuzzyMatch('弘扬', '幸福小区菜鸟驿站'), false)
  assert.equal(fuzzyMatch('弘', '幸福小区'), false)
})

test('空查询全部命中', () => {
  assert.equal(fuzzyMatch('', '任意内容'), true)
})
