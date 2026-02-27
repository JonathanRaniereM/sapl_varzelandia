// frontend/webpack.config.js
const path = require('path');

module.exports = {
  mode: 'production',
  entry: './src/__global/main.js', // ajuste conforme necessário
  output: {
    filename: 'bundle.js',
    path: path.resolve(__dirname, 'dist'),
    publicPath: '/static/sapl/frontend/', // Deve corresponder ao 'publicPath' no webpack-stats.json
  },
  devServer: {
    contentBase: path.join(__dirname, 'dist'),
    compress: true,
    port: 8080,
    hot: true,
    publicPath: '/static/sapl/frontend/',
    watchContentBase: true,
  },
  // Outras configurações como loaders, plugins, etc.
};
