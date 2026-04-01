const express = require('express');
const bcrypt = require('bcrypt');
const multer = require('multer');
const path = require('path');
const { v4: uuidv4 } = require('uuid');
const { pool } = require('../db');
const { generateToken, authMiddleware } = require('../auth');

const avatarStorage = multer.diskStorage({
  destination: (req, file, cb) => cb(null, path.join(__dirname, '..', '..', 'uploads', 'avatars')),
  filename: (req, file, cb) => cb(null, `${uuidv4()}${path.extname(file.originalname)}`)
});
const avatarUpload = multer({
  storage: avatarStorage,
  limits: { fileSize: 5 * 1024 * 1024 },
  fileFilter: (req, file, cb) => {
    if (file.mimetype.startsWith('image/')) cb(null, true);
    else cb(new Error('Only images'));
  }
});

const router = express.Router();

router.post('/register', async (req, res) => {
  try {
    const { username, display_name, password } = req.body;
    if (!username || !password || !display_name) {
      return res.status(400).json({ error: 'All fields required' });
    }
    const existing = await pool.query('SELECT id FROM users WHERE username = $1', [username]);
    if (existing.rows.length) {
      return res.status(400).json({ error: 'Username taken' });
    }
    const hash = await bcrypt.hash(password, 10);
    const result = await pool.query(
      'INSERT INTO users (username, display_name, password_hash) VALUES ($1, $2, $3) RETURNING id, username, display_name, avatar',
      [username, display_name, hash]
    );
    const user = result.rows[0];
    const token = generateToken(user);
    res.cookie('token', token, { httpOnly: true, maxAge: 30 * 24 * 60 * 60 * 1000 });
    res.json({ user, token });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

router.post('/login', async (req, res) => {
  try {
    const { username, password } = req.body;
    const result = await pool.query('SELECT * FROM users WHERE username = $1', [username]);
    if (!result.rows.length) {
      return res.status(400).json({ error: 'User not found' });
    }
    const user = result.rows[0];
    const valid = await bcrypt.compare(password, user.password_hash);
    if (!valid) {
      return res.status(400).json({ error: 'Wrong password' });
    }
    const token = generateToken(user);
    res.cookie('token', token, { httpOnly: true, maxAge: 30 * 24 * 60 * 60 * 1000 });
    res.json({
      user: { id: user.id, username: user.username, display_name: user.display_name, avatar: user.avatar },
      token
    });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

router.get('/me', authMiddleware, async (req, res) => {
  try {
    const result = await pool.query(
      'SELECT id, username, display_name, avatar FROM users WHERE id = $1',
      [req.user.id]
    );
    if (!result.rows.length) return res.status(404).json({ error: 'User not found' });
    res.json({ user: result.rows[0] });
  } catch (err) {
    res.status(500).json({ error: 'Server error' });
  }
});

router.get('/users', authMiddleware, async (req, res) => {
  try {
    const { search } = req.query;
    let result;
    if (search) {
      result = await pool.query(
        'SELECT id, username, display_name, avatar FROM users WHERE username ILIKE $1 OR display_name ILIKE $1 ORDER BY display_name LIMIT 20',
        [`%${search}%`]
      );
    } else {
      result = await pool.query(
        'SELECT id, username, display_name, avatar FROM users WHERE id != $1 ORDER BY display_name LIMIT 50',
        [req.user.id]
      );
    }
    res.json({ users: result.rows });
  } catch (err) {
    res.status(500).json({ error: 'Server error' });
  }
});

router.post('/profile', authMiddleware, avatarUpload.single('avatar'), async (req, res) => {
  try {
    const { display_name, current_password, new_password } = req.body;
    const updates = [];
    const values = [];
    let idx = 1;

    if (display_name && display_name.trim()) {
      updates.push(`display_name = $${idx++}`);
      values.push(display_name.trim());
    }

    if (req.file) {
      updates.push(`avatar = $${idx++}`);
      values.push(`/uploads/avatars/${req.file.filename}`);
    }

    if (current_password && new_password) {
      const userRow = await pool.query('SELECT password_hash FROM users WHERE id = $1', [req.user.id]);
      const valid = await bcrypt.compare(current_password, userRow.rows[0].password_hash);
      if (!valid) return res.status(400).json({ error: 'Неверный текущий пароль' });
      updates.push(`password_hash = $${idx++}`);
      values.push(await bcrypt.hash(new_password, 10));
    }

    if (!updates.length) return res.status(400).json({ error: 'Нечего обновлять' });

    values.push(req.user.id);
    const result = await pool.query(
      `UPDATE users SET ${updates.join(', ')} WHERE id = $${idx} RETURNING id, username, display_name, avatar`,
      values
    );
    res.json({ user: result.rows[0] });
  } catch (err) {
    console.error(err);
    res.status(500).json({ error: 'Server error' });
  }
});

router.post('/logout', (req, res) => {
  res.clearCookie('token');
  res.json({ ok: true });
});

module.exports = router;
